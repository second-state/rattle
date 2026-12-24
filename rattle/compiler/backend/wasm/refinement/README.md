# Phase one checklist for MIR to WebAssembly

**Goal.** Given a verified MIR program and the exact module bytes produced from it, show that every execution allowed by the Wasm and host models has an observable behavior allowed by MIR. State the resource and progress assumptions explicitly. The native backend's [`IsBuiltFrom`](../../codegen/specs/Program.antt) and [behavior relation](../../refinement/behavior/src/Behavior.antt) are the starting points.

**Trust boundary.** Assume WasmEdge implements the WebAssembly instructions and the specified host calls. The Rattle code in [`library/wasi`](../../../../library/wasi) is part of the proof obligation. Keep engine correctness, including interpreter, JIT and AOT implementation correctness, for phase two. The [existing trusted base](../../../../docs/THREAT_MODEL.md#what-is-trusted) still applies.

## First milestone

Start with a single thread, no foreign code, no input or heap access and a constant `u8` return. The only host import is `wasi_snapshot_preview1.proc_exit`. The host must terminate with the supplied status on that call and report success on a normal return from `_start`.

- [x] **Model the exit path.** [`finish_shows_return`](src/Lib.antt) connects the model of [`finish`](../../../../library/wasi/src/start.rt) to MIR's `Shows` for an already returned byte. Given ordered 32-bit bounds and at least 16 free bytes, zero restores the stack pointer and returns normally. Every nonzero byte reaches `proc_exit` unchanged. The separate `traps_without_room` lemma covers insufficient space.
- [x] **Check the examples on WasmEdge.** [`finish.py`](../../../../tests/wasm/finish.py) compiles [`rows`](../../../../tests/prover/claims/rows/src/main.rt) and [`total`](../../../../tests/prover/claims/total/src/main.rt). With a 16-byte stack their statuses are 0 and 3. With zero bytes both must trap. These tests run in three modes and provide empirical evidence only.
- [ ] **Relate emitted bytes to the model.** Decode and validate the sections, signatures, globals, exports and reachable instructions emitted by [`module.rt`](../src/module.rt). Prove that `_start` calls the correct `main` and that the emitted frame guard, branch and host call implement the exit model. Reject a changed return constant, swapped function indices or a missing guard.
- [ ] **Connect the verified MIR.** Bind the checked MIR, entry point, compiler options and runtime to the exact output bytes. Show that the MIR run and Wasm execution reach the related return states. Require an explicit error or an unverified result for unsupported programs and missing evidence. The current [driver](../../../../wasm.sh) uses `--unproved`.
- [ ] **Check the complete claim in CI.** Require AnTT to check the proof with no holes or added axioms. Include a negative test that changes a byte in the module. Show that a sufficient stack guarantees progress for these programs so an unconditional trap cannot satisfy the claim.

## Extending coverage

- [ ] Prove scalar operations, calls, control flow, memory bounds and the representation of MIR's 64-bit pointers in Wasm32 linear memory.
- [ ] Relate observable host requests and replies, starting with `fd_write` and partial writes. State the contracts for every reachable import before extending claims to files and WasmEdge sockets.
- [ ] Define how traps, resource refusals, divergence and scheduling relate to MIR. Restrict claims to supported programs until the serial scheduler can justify the required progress properties.

## Reproduce the first checks

From `rattle/`, use the AnTT binary from a source bootstrap and an initialized WebAssembly compiler.

```sh
build/cargo/release/antt check --no-cache compiler/backend/wasm/refinement/src
python3 -B tests/wasm/finish.py
```

The Bazel target is `//compiler/backend/wasm/refinement:refinement_test`. The [integration suite](../../../../tests/wasm/check.sh) always runs the execution checks and runs AnTT when the bootstrap checker is present. The SDK alone has no proof checker.
