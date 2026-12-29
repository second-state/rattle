# The WebAssembly backend

This turns the MIR of a whole program into one WebAssembly module, which imports only WASI's first preview, and WasmEdge's sockets if the program opens one. We test the modules with WasmEdge 0.19.0, and they need no more than WebAssembly 2.0.

**The default build skips proofs.** In a source checkout, [`./wasm.sh verify-mir`](refinement/README.md) checks an exact module against MIR with AnTT. With `--expect BYTE`, `--overflow` or `--cycle PREFIX PERIOD`, it checks [execution replay](refinement/README.md#replaying-a-compiled-command) for supported commands. With `--expect`, repeat `--refused-map BYTES` to check [memory32 capacity refusals](refinement/README.md#checking-memory32-capacity-refusals) in order. Without these flags it accepts a constant return or [one literal write to stdout](../../../examples/WASM.md#verified-hello-world) followed by a return of 0. The write uses a specialized lowering. Use `recheck-mir` to check a saved module and report against a fresh build. Source contracts, general programs and the full [WASI runtime](../../../library/wasi) remain outside this check.

[`./wasm.sh verify-write-all`](refinement/README.md#check-write_all) checks a specialized output loop against the descriptor write contract. It covers partial writes, interrupts and failures. The separate `recheck-write-all` command requires that same contract scope.

On Linux x86-64 with AVX2, [try the prebuilt SDK](../../../examples/WASM.md#compile-with-the-prebuilt-sdk) to compile a program immediately. To build the backend in this checkout with an existing Rattle compiler, run these commands from `rattle/`.

```sh
./wasm.sh setup build/rattle    # once: builds this compiler, and the library's MIR
./wasm.sh tests/programs/hello/src/main.rt build/hello.wasm
wasmedge build/hello.wasm
```

`setup` takes any stage of the compiler and needs the sources that `bootstrap.sh` generates in `build/`. On a fresh checkout, follow the [bootstrap prerequisites](../../../README.md#building-from-source) and use `./bootstrap.sh --stage1` followed by `./wasm.sh setup build/stage1/bootstrap`. This still takes hours. Setup and builds by label use Python 3.10 or later with only its standard library. `wasm.sh` also takes the label of a program that a `BUILD.bazel` has, such as `examples/zlib/compress:compress` or `examples/ray_tracer/demo:demo`.

What it runs is `//compiler/cli/wasm:wasm_compiler`, which has the bootstrap compiler's steps and `wasm`. That is a program of its own because `rattle` has a verdict, and so can't depend on a crate without proofs.

## Running a module

- **Files**: A program sees only the directories that `--dir` gives it. It starts in `/`, and one that is given as `.` is there, as with `wasmedge --dir .:data program.wasm`.
- **Speed**: WasmEdge interprets a module by default. Use `--log-level error --run-mode jit` to compile at startup without compilation messages on stdout. `wasmedge compile --wasm-2 input.wasm compiled.wasm` prepares a separate module for `--run-mode aot`.
- **Stack**: The default is 8 MiB. A target's nonzero `stack_size` replaces that default, and `./wasm.sh LABEL OUTPUT --stack-size BYTES` overrides either. WasmEdge independently limits call depth. Its `--stack-size-limit` raises that limit.
- **Status**: WasmEdge exits with `main`'s status, or with 134 if the program aborts.

## Exported functions

A module exports `_start`, which runs the program's `main`, and `memory`. Each `--export NAME` adds a function of the program's crate, which a host then calls by its name. A crate that has an export needs no `main`, and its module then has no `_start`.

```sh
./wasm.sh examples/axum_host/handlers:handlers build/handlers.wasm --export fibonacci --export upper
wasmedge --reactor build/handlers.wasm fibonacci 10      # prints 1, 0, 55 and 0: `Some(55)`
```

`NAME` is the function's path in the crate, such as `upper::upper`, or the end of it if only one function has that end. The export is called by the path's last name. An exported function has the parameters and results that it has inside the module, with nothing in between, so the host calls the code that the crate's other functions call.

| In Rattle | In WebAssembly |
|---|---|
| `bool`, and an integer of up to 32 bits | An `i32` |
| An integer of 64 bits, `usize`, and a pointer | An `i64` |
| `u128` and `i128` | Two `i64`s, the low half first |
| `f32`, `f64` | An `f32`, an `f64` |
| `&[T]` and `&str` | Two `i64`s: the address and the length |
| A struct, enum or tuple of up to 32 bytes | Its bytes in memory as `i64`s, the first eight first |
| `()` | Nothing |

So a `Vec<u8>` or a `String` comes back as three `i64`s, which are its address, capacity and length, and an `Option<u128>` as four: 1 for a `Some`, an unused one, and the number's halves. A function that takes or gives more than 32 bytes in one value can't be exported, and neither can a generic one.

- **Memory**: A module with an export also exports `allocate`, which takes a length and gives the address of that many zero bytes. The host writes a slice's bytes there before the call. Nothing gives this room back, and nothing drops a `Vec` that the host was given, so make an instance for a call or for a few.
- **The allocator**: A crate without a `main` names its allocator, as with `#[global_allocator] static HEAP: std::alloc::Heap = std::alloc::Heap;`.
- **Contracts**: The host has to keep what an exported function `requires`, as any caller does, and nothing checks that it does. One that never returns a reference to the host's bytes keeps the borrow rules.
- **WASI**: A module imports only what its reachable code needs. If that includes arguments or environment variables, the module reads them from WASI once on the first call to `_start` or a requested export. Calling `allocate` first is safe. The axum handlers need no WASI.
- **Reactor initialization**: WasmEdge's `--reactor` calls `_initialize` automatically when present. An export with this name must take no arguments and return `()`.

[`examples/axum_host`](../../../examples/axum_host/README.md) calls exported functions from Rust, and [`tests/wasm/exports.sh`](../../../tests/wasm/exports.sh) from WasmEdge's command line.

## The target

MIR has the layouts of x86-64, and code is chosen by `cfg` for it. This keeps both, so a module's MIR is what an executable's is, and pointers have 64 bits. WebAssembly's memory has 32-bit addresses here, so each access wraps its pointer. Arithmetic on pointers stays exact, and an address past 4 GiB is only possible where MIR has no meaning.

## Code

- **Every function is compiled for each list of generic arguments** that the program reaches from `main`. No code is shared between them, and MIR is compiled as it is, without the optimizer's passes. One whose arguments nest deeper than twice `max_type_depth` aborts as it starts, as on x86-64, so a function that calls itself with ever larger types isn't compiled forever.
- **Values are in locals.** An aggregate of up to 32 bytes is its image in memory, as `i64`s, and a vector is some `v128`s. Anything larger, and whatever has its address taken, is in a frame on a stack in memory. `kind.rt` has the rules, and a function's signature follows from them.
- **A table for a `dyn` has the witness's number**, and pointers to the methods and to the tables below it. Code that needs more, such as a generic method that a `dyn` calls, is compiled for every witness that has a table, and picks one by that number. If the program turns out to have more of them, that code is compiled again.
- **A coroutine starts with a jump** to the statement that has the label to resume at. The structure around it lets it in.
- **An abort is `unreachable`.**

Memory has nothing below 1024, then the main stack, the statics and tables, and then the pages that the runtime gives out. Two mutable globals hold the active stack pointer and lower bound. Every non-leaf function reserves at least 16 bytes, including recursive functions whose variables fit in Wasm locals. An allocation below the lower bound traps.

## The runtime

`//library/wasi` is an ordinary crate, whose MIR goes into each program.

- `calls.rt` has a function for each of Linux's system calls that the library makes and WASI can do. The other calls fail with `ENOSYS`.
- `host.rt` declares WASI's functions. A call to one becomes an import.
- `sockets.rt` has Linux's calls on sockets, over the ones that WasmEdge adds to WASI. Only a program that makes such a call imports them, and it then runs on no other host. [The examples](../../../examples/WASM.md) have HTTP servers.
- `arithmetic.rt` and `floats.rt` do what no instruction does, such as 128-bit division and a fused multiply-add.
- `threads.rt` runs threads one at a time. Spawning one reserves a private stack with the requested size rounded up to 16 bytes, or the module default for a zero request. A failed reservation leaves ownership of the closure with the caller. When another thread waits, or seems to by its atomic operations, the queued thread runs to completion. The compiler lowers `run_thread` to a stack switch and an indirect call. On return it restores the parent's bounds and the runtime recycles the child's pages. Thread-local storage is separate from the stack.

`host.rt` declares all 69 functions that WasmEdge 0.19.0 has in `wasi_snapshot_preview1`. The library's calls reach most of them. A program gets at the others, such as `sock_getaddrinfo`, `fd_renumber` and `proc_raise`, by depending on `//library/wasi` and calling `wasi::host`, as [`tests/wasm/host`](../../../tests/wasm/host/src/main.rs) does for each of them.

WasmEdge has no per-call `MSG_DONTWAIT`. On a blocking socket the runtime sets the descriptor to nonblocking for a single send or receive and restores its flags afterwards. This relies on running one thread at a time. If the descriptor lacks the right to change flags, the call fails before transferring bytes. A vectored message uses one host call for up to 1,024 buffers.

## Evaluation priorities

1. **Carry verified MIR guarantees to Wasm.** The [phase one checklist](refinement/README.md) covers constant returns, one output request and a contract check for repeated writes. It treats WasmEdge and specified host operations as trusted. Proving the engine implements those specifications is a separate phase.
2. **Close compatibility gaps.** Track stack limits, scheduling, descriptors and sockets against the [known failures](../../../tests/wasm/unsupported.txt). Keep unsupported behavior and skipped cases visible in regression reports.
3. **Keep the SDK reproducible.** Rebuild the compiler, run the five demos in all three modes and reproduce their modules from the unpacked SDK before publishing a release.

The [Wasm machine and MIR simulation](refinement/README.md#wasm-machine-and-mir-simulation) cover ordinary codegen for a constant return and [complete scalar commands](refinement/README.md#checking-a-complete-scalar-command). In the [integration test](../../../tests/wasm/machine.py), `main` chains calls to `loops::count` and wrapping arithmetic helpers, compares the result and returns a byte. AnTT checks all five packed functions against the [compiler's own MIR format and semantics](refinement/README.md#checking-against-the-compilers-mir-semantics) and checks the entire Wasm file, including `_start` and the WASI exit routine. With at least 32 bytes of guest stack and a representable stack top, the model terminates with the same status as a fair execution of that MIR.

The same test checks a [compiled entry with a mutable stack slot](refinement/README.md#checking-a-compiled-stack-slot). For any two `u8` literals and a representable stack top with at least 16 bytes of stack, the proof follows allocation, initialization, overwrite through a mutable reference, load, release and return. A [two-slot entry](refinement/README.md#checking-two-live-stack-slots) adds a four-byte word at offset 4. AnTT proves that both word stores preserve the neighboring byte and that the full word determines which branch returns.

[The full execution theorem](refinement/README.md#observing-the-full-execution) covers the running prefix and the final outcome of each certified pure command. Its single conclusion covers successful exits, verified guest stack refusals and silent divergence.

The [function extension theorem](refinement/README.md#extending-the-mir-function-table) preserves all execution replay outcomes when the MIR program contains additional functions. This includes stack refusals, silent divergence and both memory growth budgets. The larger program must keep the original definitions, declarations and statics. Given native correctness of that program, [contract transfer](refinement/README.md#inheriting-a-verified-mir-contract) carries its entry guarantees to Wasm observations. The constant-return checker proves a fixed contract for the projected MIR crate. Checking a particular source contract still requires a proof about that source build.

The [execution replay proof](refinement/README.md#replaying-a-compiled-command) checks finite pure commands using the same rule for loops, recursive calls, branches and computed memory accesses. It checks every packed function against the compiler's MIR semantics, matches calls and memory operations as the two machines run, and re-encodes the full Wasm file. Integration compares these certificates with WasmEdge interpreter, JIT and AOT. The [replay driver](../../../tests/wasm/replay.py) infers stack placements and the execution length within a configurable step budget. A [stack overflow certificate](refinement/README.md#refusing-a-frame-reservation) follows the same execution up to a failing frame guard, proves that MIR permits the refusal and rules out any successful exit. The [cycle proof](refinement/README.md#proving-silent-divergence) checks a positive period on both machines and proves that a fair MIR run explains silent divergence.

Add [`--check-unit`](refinement/README.md#checking-the-application-unit) to a replay to check the application’s checksummed `.mir` payload, entry name and function definitions against the projection. Imported functions and declarations still come from the projection. Use the same option on recheck.

For a `FOLDER:NAME` target, [`--link-units`](refinement/README.md#linking-local-mir-units) checks the replay against the native link of all local MIR units. All projected definitions must be available locally. This includes the statics in native loader order. For a pure target, [`--prove-total BYTE`](refinement/README.md#proving-a-total-contract-for-linked-mir) adds the native type checker and proves termination under fair scheduling. It checks the returned byte independently of the Wasm outcome, even when a short guest stack causes overflow.

For pure programs without their own statics, the same certificate proves the native Linux `IsVerified` judgment for every valid argument list and environment. It checks the loader's three input arrays and transfers the resulting no-I/O contract to Wasm. The `linux_observation` theorem preserves the fair MIR run, its observation clock and resource ledger for each input. A module without a page allocator can also check `--growth-bytes 0` under either budget. The program does not inspect those arrays. The checker derives the contract from linked MIR independently of any source annotations.

For [commands with statics](refinement/README.md#loading-statics-and-active-data-segments), all three replay outcomes check the packed initializers and the complete active data section. The MIR loader checks placement hints from codegen. Its memory and the Wasm model must agree on every initialized byte, including bytes the command never reads. The projection [follows pointers between statics](refinement/README.md#following-pointers-between-statics), including cycles and offsets into arrays. Returning and overflowing commands can also use proved recursive calls.

The checker can [split large initial images](refinement/README.md#checking-large-static-objects) into separate AnTT proofs. The final range includes every remaining byte regardless of the size hint. Replay can reuse the comparison for unchanged statics [across stack writes](refinement/README.md#preserving-statics-across-writes) by checking the memory after each instruction.

For [repeated static arrays](refinement/README.md#loading-repeated-arrays), AnTT proves that encoding the element once gives the same loader result. The sample reads the last record of an 82,432-byte array and rejects a load from an equal neighboring record.

The [empty vector example](refinement/README.md#computing-finite-mir-executions) checks creation, inspection and drop across a projection of 145 functions. Ordinary return proofs compute finite MIR trees and prove that every scheduled step agrees with the original MIR machine. The [thread-local example](refinement/README.md#looking-up-thread-local-storage) also checks lazy zero initialization and updates across calls.

The [function pointer examples](refinement/README.md#calling-through-a-function-pointer) check the fixed function table, the signature used by `call_indirect` and the concrete target selected by MIR. One command replaces a pointer in a stack slot between calls. Another detects a call to the wrong function even when both functions return the same value.

The [heap examples](refinement/README.md#checking-heap-memory-between-moves) check allocation, dereference and drop of a box in 22,200 Wasm steps and ten pushes, growth and drop of a byte vector in 23,939 steps. The proof rechecks changed bytes at each synchronization and preserves the image of untouched memory, including large page mappings. A general allocator proof remains open.

[Switch replay](refinement/README.md#following-a-switch) follows the MIR arm selected by the real value. It checks variant tags, optional pointer niches, constant branches and dense Wasm branch tables.

[Integer replay](refinement/README.md#checking-integer-operations) checks unsigned division, remainder, comparisons, shifts, rotations and bit counts on u32 and u64. For saturating u64 multiplication it checks both words returned by the widening helper before the caller handles overflow. The call checks also accept i32 values. Signed division and signed ordering remain open.

[Aggregate calls](refinement/README.md#passing-aggregates-across-calls) check zero to four i64 words per value against the MIR layout, including mixed signatures and calls returning a pointer field.

For [larger values](refinement/README.md#passing-large-values-through-memory), replay checks the bytes at each indirect argument and remembers the caller's destination across nested calls. It checks 16-byte vector transfers and bulk copies between stack temporaries and MIR blocks.

For [bulk memory operations](refinement/README.md#copying-and-filling-mir-byte-ranges), one Wasm `memory.copy` can match both a MIR load and a MIR store. Replay checks both addresses and the byte count, including overlapping copies.

For [single-threaded atomics](refinement/README.md#replaying-atomic-operations-on-one-thread), replay checks the Wasm accesses against the MIR atomic request. Updates such as `fetch_add` must read and write the same location with the same width.

[Named aggregates](refinement/README.md#checking-named-type-layouts) carry their packed type definitions into the MIR layout engine. Replay checks field accesses on the stack, in static data and in mapped memory, including nested generic fields and explicit field reordering.

For [aggregate copies](refinement/README.md#copying-an-aggregate-across-live-blocks), replay matches one MIR access to a sequence of Wasm loads or stores. It checks every part's width and effective address, including writes that leave the bytes unchanged.

[Generic call replay](refinement/README.md#resolving-generic-calls-and-raw-pointers) distinguishes instances of a single MIR function even when they share a Wasm signature. [Static trait calls](refinement/README.md#resolving-static-trait-methods) use checked impl declarations to resolve methods and associated types. Replay checks the ordinary pointer arithmetic helpers on stack and mapped memory, including unaligned accesses and a pointer recovered from an exposed address.

The [memory growth rules](refinement/README.md#growing-linear-memory-and-mapping-fresh-pages) relate a fresh region of linear memory to a MIR page mapping and model a refused request. They assume enough host resources up to the memory32 limit. [Page mapping replay](refinement/README.md#replaying-a-compiled-page-mapping) follows the emitted allocator through successful mapping, whole or partial release and reuse. Reusing an address requires zeroed bytes and fresh MIR provenance.

Use `--expect BYTE --growth-bytes BYTES` to [check cumulative host growth](refinement/README.md#checking-host-growth-against-mir-usage) during mapping and remapping. This also works with `--refused-map`. The default `--growth-budget mir` requires the original MIR budget. With [`--growth-budget wasm`](refinement/README.md#allowing-whole-wasm-pages), the proof rounds the cumulative ceiling up to whole 64 KiB pages and bounds the extra space by 61,440 bytes at every running snapshot. Ordinary page replay checks memory and control flow without checking that resource bound.

[Remapping](refinement/README.md#resizing-and-moving-a-mapping) covers shrinking in place, moving the contents to another address and keeping the original block on refusal. A successful remap gives the result fresh provenance even at the original address.

The [recursive call proof](refinement/README.md#proving-bounds-for-recursive-calls) relates a base case and one or two descending calls on both machines. It gives return and overflow bounds for every `u32` argument of the compiled `descend`, [`visit`](../../../tests/wasm/replay_branches.rt) and [unequal-rank](../../../tests/wasm/replay_split.rt) helpers. Add [`--summarize`](refinement/README.md#composing-replay-with-call-proofs) to `--expect BYTE` or `--overflow` to apply this proof at calls during replay. The full instruction count still has to fit within `--fuel`.

The [mutable-borrow example](../../../tests/wasm/replay_recursive_store.rt) passes a caller's byte down the recursion. The proof checks the MIR pointer and Wasm address, carries the leaf's write through every return and checks the caller's read. A [second example](../../../tests/wasm/replay_descent_store.rt) writes before every recursive call. If the stack runs out, the proof checks the memory left by precisely the frames that fit.

The [indexed example](../../../tests/wasm/replay_indexed_store.rt) writes a different array element at each depth. It writes 7 before calling the child and 9 after the child returns. [The proof](refinement/README.md#indexed-writes-through-a-mutable-borrow) checks the computed addresses against the array length in MIR. With an 80-byte stack the command exits with 42 and leaves `[41, 9, 9, 9]`. With 48 bytes the stack guard traps and leaves `[0, 0, 7, 7]`.

The [two-array example](../../../tests/wasm/replay_paired_store.rt) borrows two independent arrays. The [same simulation](refinement/README.md#writing-to-two-borrowed-arrays) checks which pointer receives each write. A successful call updates both arrays. If any frame is refused, only the first array can have changed.

The [nested call test](refinement/README.md#keeping-a-caller-pointer-across-a-nested-call) keeps a mutable reference in `main` while `inner` allocates, overwrites and releases its own byte. The [general chain proof](refinement/README.md#preserving-live-blocks-across-a-chain-of-calls) handles any finite number of these direct calls. Each caller recovers its byte after the child returns. The command needs 16 bytes per frame and a representable stack top. A separate proof covers short-stack traps. These stack proofs run in the integration test.

## What is missing

- **Threads that take turns.** A thread that waits for one that waits for it, such as over a full channel, ends the program with a message. If it waits in a loop of its own, it never ends.
- **Linux main stack growth and fallback.** The main stack has a fixed size in linear memory. It cannot grow under an unlimited process stack limit or retry an oversized request with less memory. The test runner translates finite `ulimit -s` values that fit into the guest stack into bytes. Other Linux resource limits are not emulated.
- **What WASI's first preview has no calls for**: pipes, copying descriptors, signals and other processes. Of sockets, there are streams and datagrams over IPv4, IPv6 and paths, with `--allow-af-unix` for the last. There are no pairs of sockets, and only the options of a socket itself: none of TCP or IP, and setting one of those, like `TCP_NODELAY`, is an error. A descriptor's number isn't small. Files have no owners, and always seem to have the usual permissions.
- **Many `dyn`s opened inside each other.** The innermost code is compiled for each combination of the types that they can have, and more than 4096 copies are refused.
- The vector operations for SHA-256, `ShuffleBy`, and masked operations on 128-bit lanes.
- Pointers to a generic method of a `dyn`, and an `await` inside code that opens a `dyn`.
- Statics that don't fit into 4 GiB together with the stack.

The last four are errors of the compiler, which name the function.

## On another machine

Rattle's compiler runs on x86-64 Linux. On another machine, such as a Mac, [`tests/wasm/container/run.sh`](../../../tests/wasm/container/run.sh) runs a command in a container for that, which Docker emulates. Its image has what the bootstrap needs, Bazel, and WasmEdge.

```sh
tests/wasm/container/run.sh ./bootstrap.sh --stage1
tests/wasm/container/run.sh ./wasm.sh setup build/stage1/bootstrap
tests/wasm/container/run.sh ./wasm.sh examples/wasi_text:wasi_text build/wasi_text.wasm
echo "some text" | wasmedge build/wasi_text.wasm reverse       # outside the container
```

The checkout is mounted, so what a command writes to `build/` is there afterwards. The wrapper uses the caller's user and group IDs, or container root when rootless Docker maps it to the caller. Bazel and Cargo use a volume named `rattle-cache-UID-GID`. A module runs outside the container too, on any machine that has WasmEdge. For a server inside it, `PUBLISH=8080` lets a browser outside reach that port.

## Testing

Run `tests/wasm/check.sh --quick` from `rattle/` to check the scripts, the inventory and the imports without a compiler. It needs Git, Python 3.10+, WABT, WasmEdge 0.19.0 and a loopback interface. Set `WASMEDGE` to the executable path if it isn't on `PATH`.

After `./wasm.sh setup`, run `tests/wasm/check.sh` for the same checks plus the compiled programs and examples. The host test and 13 programs must pass in both interpreter and JIT modes, including sockets, nested threads, stack overflow and allocation failure. The reports are in `build/wasm/tests/report.interpreter` and `report.jit`. WABT checks the linked stack bounds, all 69 host imports and a socket-free `hello`. The same five portable demo modules run in interpreter and JIT modes and are compiled to separate AOT modules under `build/wasm/examples/aot/`.

With AnTT installed, the suite also checks the output examples. The scripted `write_all` host test needs `cc` and WasmEdge 0.19.0 headers and libraries. Set `WASMEDGE_SDK` to the installation root to require it, as CI does. Otherwise it runs when both are found alongside the CLI and on `PATH`.

The [GitHub Actions workflow](../../../../.github/workflows/wasmedge.yml) builds AnTT and checks the proofs without cached verdicts in the `proof` job. After `quick` passes, `compiler` rebuilds the Wasm compiler and libraries once. Independent runners use those same build outputs and the checked AnTT binary. Each runner starts with a fresh checkout. To reproduce a single job after setup, run the corresponding command from `rattle/`.

| Job | Local command |
|---|---|
| `certificates` | `python3 -B -u tests/wasm/certificates.py` |
| `machine-abi` | `python3 -B -u tests/wasm/machine.py --group abi` |
| `machine-memory` | `python3 -B -u tests/wasm/machine.py --group memory` |
| `machine-calls` | `python3 -B -u tests/wasm/machine.py --group calls` |
| `runtime` | `tests/wasm/check.sh --runtime && python3 -B tests/wasm/package.py` |
| `inventory` | `SECONDS_EACH=1200 WAIT_SECONDS=60 tests/wasm/regression.sh` |

Running `machine.py` without a group runs all three groups. The runtime job checks the Hello World and write_all contracts and packages the same five demo modules that passed in all three modes. Pull requests omit only the inventory. Pushes to `main`, SDK tags, manual runs and the weekly schedule include it. The `integration` job collects the reports as `wasmedge-reports` and requires every scheduled suite to pass before an SDK tag can publish. Specify a runner label on manual dispatch for an additional build from AnTT stage one. That Linux x86-64 runner needs Docker and at least 32 GiB of RAM.

To run individual checks before building the compiler, use these commands.

```sh
tests/wasm/run.sh --list tests/library/formatting tests/config
python3 tests/wasm/imports.py
tests/wasm/runner.sh
python3 -B tests/wasm/scripts.py
```

- `--list` prints one label per test, including skipped and manual tests. It needs no WasmEdge installation. The runner accepts folders, BUILD files and individual test labels together. Repeated selections of the same test run once.
- [`imports.py`](../../../tests/wasm/imports.py) checks that the backend and `host.rt` name the same functions and the host test calls each one. WasmEdge 0.19.0 links a small WAT module with the declared signatures and runs an empty entry point. Calling the functions and checking the compiler's encoding require separate tests.
- [`runner.sh`](../../../tests/wasm/runner.sh) uses WABT's `wat2wasm` in place of the Rattle compiler. It checks the scripts against WasmEdge, including a trap, a missing import, an invalid module and an unrelated compilation failure for a test with a known limitation.
- [`scripts.py`](../../../tests/wasm/scripts.py) checks that the web tests preserve existing files, that another listener cannot make a server test pass, and that the container wrapper selects the expected user and cache. It opens a loopback port and uses a stand-in for Docker.

After `./wasm.sh setup`, run the programs themselves.

```sh
tests/wasm/run.sh tests/first_programs/*/BUILD.bazel tests/programs/*/BUILD.bazel
WASMEDGE_MODE=jit tests/wasm/run.sh tests/main tests/config:huge_thread
```

The runner validates each module with `wasmedge validate --wasm-2` and compares its output and status with the x86-64 test's expectations. It skips tests that need foreign code, signals, processor features, table limits or generated inputs and outputs. Pass `--include-manual` to include large manual tests. Two of these compile 80,000 functions each. `SECONDS_EACH` limits compilation, validation and execution separately to 600 seconds each by default.

[`unsupported.txt`](../../../tests/wasm/unsupported.txt) records expected mismatches. An unexpected pass fails the run. A compiler rejection must match the listed diagnostic, a scheduler abort must report the dependency cycle, and an output mismatch requires the correct exit status. Only `timeout:` entries can accept an execution timeout. `WAIT_SECONDS` can shorten their execution limit. Check `build/wasm/tests/report` and the per-test logs in that directory for details.

```sh
tests/wasm/examples.sh
WASMEDGE_MODE=jit tests/wasm/examples.sh --built
WASMEDGE_MODE=aot tests/wasm/examples.sh --built
```

This compiles [the examples](../../../examples/WASM.md) and tests them on WasmEdge. It runs the calculator's 49 cases, 125 checks of the web framework over TCP, eight checks of the single-file server, and commands for the text and terminal programs. Both servers must report that they bound their port before the tests start. The web demo uses a temporary copy of its assets. Set `PORT` to choose the first of two consecutive ports, by default 18080 and 18081.

```sh
tests/wasm/host.sh
tests/wasm/run.sh tests/wasm/peers tests/wasm/sockets
```

`host.sh` compares the results of all 69 imports with [the expected output](../../../tests/wasm/host/expected.txt). It also exercises the Linux wrappers with a full send buffer, restricted descriptor rights, large vectored datagrams and invalid `ppoll` timeouts. Its execution timeout defaults to 60 seconds. Set `WASMEDGE` to the executable path for `host.sh` and `examples.sh`.

The second command exercises the standard library's sockets. WasmEdge resolves Unix socket paths directly on the host. Only `host.sh` and the `tests/wasm/sockets:sockets` program get `--allow-af-unix`. Each uses a fresh short directory under `/tmp` and removes it on exit.

### How tests are found

The compiler and the runner share [`targets.py`](../../cli/wasm/targets.py). It reads the subset of BUILD syntax used here, including comprehensions, package-local file globs, aliases and the default arm of `select`. It never executes a BUILD file or loads a Starlark macro. Unsupported expressions in the required attributes cause an error. Tests hidden inside other macros need Bazel to enumerate them.

To list all direct `program_test` calls, including those in comprehensions, use Bash from `rattle/`.

```sh
mapfile -t files < <(git grep -l 'program_test(' -- '**/BUILD.bazel')
tests/wasm/run.sh --list "${files[@]}"
```

The inventory has 1,090 distinct tests, including 191 produced by 31 comprehensions. Three calls to a different rule of the same name in `compiler/` take a prebuilt `program` and are excluded. Run `WAIT_SECONDS=60 tests/wasm/regression.sh` to exercise this inventory. It sends 15 computationally expensive programs to the JIT and the rest to the interpreter. It checks the combined reports against the discovered labels, including known limitations and explicit skips. See `build/wasm/tests/inventory.interpreter` and `inventory.jit`.

## SDK and releases

After `tests/wasm/check.sh`, run `python3 -B tests/wasm/package.py`. It unpacks both archives in a temporary directory, runs a freshly compiled `hello` and rebuilds all five demo modules with the SDK. Each must match its tested counterpart byte for byte. The SDK, portable demo ZIP, checksums and pull request snippet are in `build/wasm/dist/`.

For regular CI builds the workflow checks a pinned SDK digest before extracting its compiler, ABI table listings and compiler source hash. It rebuilds the compiler and libraries from the checkout inside a container with external networking disabled. Changes to the generated inputs require a fresh bootstrap. To update the seed, verify the new SDK independently and change both its URL and digest in the workflow.

Pushing a new `wasmedge-sdk-v*` tag on a commit reachable from `main` runs the full suite. After it passes, a separate job with release permissions publishes the tested artifacts. Use a fresh tag for each release. The packaging step compiles the axum host's handlers with `--export` from the unpacked SDK and calls one, so a release without that option fails before it is published.

`examples/wasmedge/Dockerfile` pins a release by URL and digest, as the workflow does for its seed. After a release, change both pins there to use its compiler in the examples.
