# The WebAssembly backend

This turns the MIR of a whole program into one WebAssembly module, which imports only WASI's first preview, and WasmEdge's sockets if the program opens one. We test the modules with WasmEdge 0.19.0, and they need no more than WebAssembly 2.0.

**No theorem covers it.** Rattle's proofs are about MIR, so a program's contracts hold of the MIR that this reads. What comes after that, and [the runtime](../../../library/wasi), are only tested.

```sh
./wasm.sh setup build/rattle    # once: builds this compiler, and the library's MIR
./wasm.sh tests/programs/hello/src/main.rt build/hello.wasm
wasmedge build/hello.wasm
```

`setup` takes any stage of the compiler and needs the sources that `bootstrap.sh` generates in `build/`. Setup and builds by label use Python 3.10 or later with only its standard library. `wasm.sh` also takes the label of a program that a `BUILD.bazel` has, such as `examples/zlib/compress:compress` or `examples/ray_tracer/demo:demo`.

What it runs is `//compiler/cli/wasm:wasm_compiler`, which has the bootstrap compiler's steps and `wasm`. That is a program of its own because `rattle` has a verdict, and so can't depend on a crate without proofs.

## Running a module

- **Files**: A program sees only the directories that `--dir` gives it. It starts in `/`, and one that is given as `.` is there, as with `wasmedge --dir .:data program.wasm`.
- **Speed**: WasmEdge interprets a module, unless `--run-mode jit` compiles it first. `wasmedge compile` does that ahead of time, for `--run-mode aot`. Our formatter was a hundred times faster that way.
- **Stack**: `./wasm.sh`'s `--stack-size` is for what functions keep in memory, and is 8 MiB by default. WasmEdge has a limit of its own on how deep calls nest, which is lower for compiled code. Its `--stack-size-limit` raises that.
- **Status**: WasmEdge exits with `main`'s status, or with 134 if the program aborts.

## The target

MIR has the layouts of x86-64, and code is chosen by `cfg` for it. This keeps both, so a module's MIR is what an executable's is, and pointers have 64 bits. WebAssembly's memory has 32-bit addresses here, so each access wraps its pointer. Arithmetic on pointers stays exact, and an address past 4 GiB is only possible where MIR has no meaning.

## Code

- **Every function is compiled for each list of generic arguments** that the program reaches from `main`. No code is shared between them, and MIR is compiled as it is, without the optimizer's passes. One whose arguments nest deeper than twice `max_type_depth` aborts as it starts, as on x86-64, so a function that calls itself with ever larger types isn't compiled forever.
- **Values are in locals.** An aggregate of up to 32 bytes is its image in memory, as `i64`s, and a vector is some `v128`s. Anything larger, and whatever has its address taken, is in a frame on a stack in memory. `kind.rt` has the rules, and a function's signature follows from them.
- **A table for a `dyn` has the witness's number**, and pointers to the methods and to the tables below it. Code that needs more, such as a generic method that a `dyn` calls, is compiled for every witness that has a table, and picks one by that number. If the program turns out to have more of them, that code is compiled again.
- **A coroutine starts with a jump** to the statement that has the label to resume at. The structure around it lets it in.
- **An abort is `unreachable`.**

Memory has nothing below 1024, then the stack, the statics and tables, and then the pages that the runtime gives out.

## The runtime

`//library/wasi` is an ordinary crate, whose MIR goes into each program.

- `calls.rt` has a function for each of Linux's system calls that the library makes and WASI can do. The other calls fail with `ENOSYS`.
- `host.rt` declares WASI's functions. A call to one becomes an import.
- `sockets.rt` has Linux's calls on sockets, over the ones that WasmEdge adds to WASI. Only a program that makes such a call imports them, and it then runs on no other host. [The examples](../../../examples/WASM.md) have HTTP servers.

`host.rt` declares every function that WasmEdge 0.19.0 has in `wasi_snapshot_preview1`, which are 69. The library's calls reach most of them. A program gets at the others, such as `sock_getaddrinfo`, `fd_renumber` and `proc_raise`, by depending on `//library/wasi` and calling `wasi::host`, as [`tests/wasm/host`](../../../tests/wasm/host/src/main.rs) does for each of them.
- `arithmetic.rt` and `floats.rt` do what no instruction does, such as 128-bit division and a fused multiply-add.
- `threads.rt` runs threads one at a time. A new thread waits until another one waits for something, or seems to by its atomic operations. Then it runs to its end.

## What is missing

- **Threads that take turns.** A thread that waits for one that waits for it, such as over a full channel, ends the program with a message. If it waits in a loop of its own, it never ends.
- **Stack sizes.** A thread runs on the stack of the one that waits for it, so the size that it asks for is ignored, even one that Linux would refuse. `wasm.sh` doesn't read a target's `stack_size` either, so pass `--stack-size` where that matters.
- **What WASI's first preview has no calls for**: pipes, copying descriptors, signals and other processes. Of sockets, there are streams and datagrams over IPv4, IPv6 and paths, with `--allow-af-unix` for the last. There are no pairs of sockets, and only the options of a socket itself: none of TCP or IP, and setting one of those, like `TCP_NODELAY`, is an error. A descriptor's number isn't small. Files have no owners, and always seem to have the usual permissions.
- **Many `dyn`s opened inside each other.** The innermost code is compiled for each combination of the types that they can have, and more than 4096 copies are refused.
- The vector operations for SHA-256, `ShuffleBy`, and masked operations on 128-bit lanes.
- Pointers to a generic method of a `dyn`, and an `await` inside code that opens a `dyn`.
- Statics that don't fit into 4 GiB together with the stack.

The last four are errors of the compiler, which name the function.

## On another machine

Rattle's compiler runs on x86-64 Linux. On another machine, such as a Mac, [`tests/wasm/container/run.sh`](../../../tests/wasm/container/run.sh) runs a command in a container for that, which Docker emulates. Its image has what the bootstrap needs, Bazel, and WasmEdge.

```sh
tests/wasm/container/run.sh ./bootstrap.sh                      # hours, once. Its first stage is enough for `setup`
tests/wasm/container/run.sh ./wasm.sh setup build/rattle
tests/wasm/container/run.sh ./wasm.sh examples/wasi_text:wasi_text build/wasi_text.wasm
echo "some text" | wasmedge build/wasi_text.wasm reverse       # outside the container
```

The checkout is mounted, so what a command writes to `build/` is there afterwards. A module runs outside the container too, on any machine that has WasmEdge. For a server inside it, `PUBLISH=8080` lets a browser outside reach that port.

## Testing

Run these commands from `rattle/`. The first three checks work before the compiler is built.

```sh
tests/wasm/run.sh --list tests/library/formatting tests/config
python3 tests/wasm/imports.py
tests/wasm/runner.sh
```

- `--list` prints one label per test, including skipped and manual tests. It needs no WasmEdge installation.
- [`imports.py`](../../../tests/wasm/imports.py) builds a small WAT module with the signatures declared in `library/wasi/src/host.rt`. WasmEdge 0.19.0 links it and runs an empty entry point. This checks names and types. Calling the functions and checking the compiler's encoding require separate tests.
- [`runner.sh`](../../../tests/wasm/runner.sh) uses WABT's `wat2wasm` in place of the Rattle compiler. It checks the scripts against WasmEdge, including a trap, a missing import, an invalid module and an unrelated compilation failure for a test with a known limitation.

After `./wasm.sh setup`, run the programs themselves.

```sh
tests/wasm/run.sh tests/first_programs/*/BUILD.bazel tests/programs/*/BUILD.bazel
WASMEDGE="wasmedge --run-mode jit" tests/wasm/run.sh tests/main
```

The runner validates each module with `wasmedge validate --wasm-2` and compares its output and status with the x86-64 test's expectations. It skips tests that need foreign code, signals, processor features, table limits or generated inputs and outputs. Pass `--include-manual` to include large manual tests. Two of these compile 80,000 functions each. `SECONDS_EACH` limits compilation, validation and execution separately to 600 seconds each by default.

[`unsupported.txt`](../../../tests/wasm/unsupported.txt) records expected mismatches. An unexpected pass fails the run. Only entries marked `compile:` can accept a compiler rejection, and the diagnostic must match. Only `wait:` entries can accept an execution timeout. Check `build/wasm/tests/report` and the per-test logs in that directory for details.

```sh
tests/wasm/examples.sh
```

This compiles [the examples](../../../examples/WASM.md) and tests them on WasmEdge: the 49 cases of the calculator, the 125 checks of the web framework over TCP, the limits of the server in one file, and a command or a request for each of the others.

```sh
tests/wasm/host.sh
```

This runs a program that calls each of the host's 69 functions, and compares what they give with [what is expected](../../../tests/wasm/host/expected.txt). `run.sh` also runs [`tests/wasm/sockets`](../../../tests/wasm/sockets/src/main.rs), which uses the library's sockets of each kind.

### How tests are found

The compiler and the runner share [`targets.py`](../../cli/wasm/targets.py). It reads the subset of BUILD syntax used here, including comprehensions, package-local file globs, aliases and the default arm of `select`. It never executes a BUILD file or loads a Starlark macro. Unsupported expressions in the required attributes cause an error. Tests hidden inside other macros need Bazel to enumerate them.

To list all direct `program_test` calls, including those in comprehensions, use Bash from `rattle/`.

```sh
mapfile -t files < <(git grep -l 'program_test(' -- '**/BUILD.bazel')
tests/wasm/run.sh --list "${files[@]}"
```

The initial inventory has 1,088 distinct tests, including 191 produced by 31 comprehensions. Three calls to a different rule of the same name in `compiler/` take a prebuilt `program` and are excluded. The inventory measures discovery. Run the same command without `--list` to get execution results.
