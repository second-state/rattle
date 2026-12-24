# Phase one checklist for MIR to WebAssembly

**Goal.** Given a verified MIR program and the exact module bytes produced from it, show that every execution allowed by the Wasm and host models has an observable behavior allowed by MIR. State the resource and progress assumptions explicitly. The native backend's [`IsBuiltFrom`](../../codegen/specs/Program.antt) and [behavior relation](../../refinement/behavior/src/Behavior.antt) are the starting points.

## Check a constant return

Use a source checkout with an initialized WebAssembly compiler and AnTT. Run the following from `rattle/`. Set `ANTT` to an alternate checker path if needed. The default is `build/cargo/release/antt`.

```sh
./wasm.sh verify-mir tests/prover/claims/total:total build/total.wasm
./wasm.sh recheck-mir tests/prover/claims/total:total build/total.wasm
wasmedge build/total.wasm  # exits with status 3
```

Both commands accept a source file or a target, with an optional `--stack-size BYTES`. The first writes the checked bytes and `build/total.wasm.proof.json` only after a fresh AnTT verdict. The second rebuilds the MIR, checks the bytes **on disk** against a newly generated theorem, then compares the module and report with the rebuild. Use the same options. The checker never executes a proof from the report. Treat a missing or mismatched report as a failed recheck. The SHA-256 values identify the inputs and module for auditing.

The scope is a single thread, no foreign code, no input, no heap and one exact form of MIR returning a constant `u8`. A successful instantiation, enough engine resources for the three functions and at least 16 bytes of guest stack after rounding are required. The driver caps crate names at 128 UTF-8 bytes and modules at 512 bytes. Other MIR, including [Hello World](../../../../tests/programs/hello), is rejected. Ordinary `./wasm.sh INPUT OUTPUT` and the prebuilt SDK still skip verification.

## First milestone

- [x] **Model the exit path.** [`finish_shows_return`](src/Lib.antt) relates the effect of [`finish`](../../../../library/wasi/src/start.rt) to MIR's `Shows`. Zero restores the stack pointer and returns normally. Every nonzero byte reaches `proc_exit` unchanged. The separate `traps_without_room` lemma covers insufficient space.
- [x] **Relate emitted bytes to the model for each accepted module.** [Module.antt](src/Module.antt) encodes a closed instruction sequence and all sections, including type and function indices, globals, exports and names. [Execution.antt](src/Execution.antt) evaluates the same instructions starting at `_start`. The kernel checks equality of the complete file with this encoding and computes the result. A trap or exhausted evaluator cannot establish the required exit status.
- [x] **Exhibit a matching MIR run.** [Mir.antt](src/Mir.antt) uses Rattle's denotation of the reified entry, calls it from the initial state, reserves its frame, returns and halts. [`Refines`](src/Lib.antt) includes the encoding equality, successful execution and a fair MIR run explaining the terminal observation under `RattleBehavior.Allows`. The observable trace is empty and the status is the returned byte.
- [x] **Check the claim in CI.** [proofs.py](../../../../tests/wasm/proofs.py) checks the library and a false exit claim. [certificates.py](../../../../tests/wasm/certificates.py) builds and rechecks real modules for 0, 3 and 255, then changes the constant, guard, calls, import, trailing bytes and report. [finish.py](../../../../tests/wasm/finish.py) separately exercises the 0 and 16 byte stack boundaries in WasmEdge interpreter, JIT and AOT modes.
- [ ] **Link source contracts and whole-program proofs.** The current claim concerns the reified MIR entry and terminal observation only. The driver does not prove arbitrary source contracts or consume a native verdict. Link the original verified program to the entry projection and cover the full observable behavior before making a claim comparable to the native theorem.

## Trust boundary

The [existing trusted base](../../../../docs/THREAT_MODEL.md#what-is-trusted) applies. In particular, trust the frontend and the [MIR projection](../src/lib.rt) to identify the unique entry, check every local and statement, and discard only unreachable items. The [compiler](../../../cli/wasm/src/main.rt) reads the same MIR units for that projection and candidate generation. The [proof driver](../../../cli/wasm/verify.py) supplies the numeric constants, bytes and stack bounds to AnTT. The internal bootstrap link step uses `--unproved` to produce a private candidate. Its output alone carries no guarantee.

Assume the binary grammar and instruction model for this fragment agree with WebAssembly, WasmEdge implements them faithfully, `wasi_snapshot_preview1.proc_exit` terminates with the supplied status and a normal return from `_start` counts as success. The generated code for the reachable part of [`library/wasi`](../../../../library/wasi) is included in the byte and execution checks. The rest of the runtime remains a proof obligation. Engine correctness, including interpreter, JIT and AOT correctness, belongs to phase two.

## Extending coverage

- [x] [Check the single-buffer write contract](write/src/Lib.antt) against the Linux syscall table used by MIR. Given a nonempty buffer with representable fields and matching memory, the model preserves the requested length. It admits partial writes, zero progress and translated Linux errors, including the mapping of missing rights to `EBADF`. A successful count larger than the request is rejected.
- [ ] Connect the emitted `fd_write` path to that contract. Prove the bytes in memory, the iovec and count slot, error translation, and the request/reply trace of a concrete MIR program. A successful write can be short. The contract alone does not verify a Hello World module.
- [ ] Prove scalar operations, calls, control flow, memory bounds and the representation of MIR's 64-bit pointers in Wasm32 linear memory.
- [ ] Define how traps, resource refusals, divergence and scheduling relate to MIR. Restrict claims to supported programs until the serial scheduler can justify the required progress properties.

## Reproduce the checks

```sh
python3 -B tests/wasm/proofs.py
python3 -B tests/wasm/certificates.py
python3 -B tests/wasm/finish.py
```

The Bazel target for the theory is `//compiler/backend/wasm/refinement:refinement_test`. The [workflow](../../../../../.github/workflows/wasmedge.yml) builds AnTT from source. Integration requires the proof job and checks each module with that checker. The [local suite](../../../../tests/wasm/check.sh) runs the proof checks when AnTT is installed or `ANTT` is set. Both verification commands always require AnTT.
