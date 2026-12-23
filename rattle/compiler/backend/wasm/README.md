# The WebAssembly backend

This turns the MIR of a whole program into one WebAssembly module, which imports only WASI's first preview, and WasmEdge's sockets if the program opens one. We test the modules with WasmEdge 0.19.0, and they need no more than WebAssembly 2.0.

**No theorem covers it.** Rattle's proofs are about MIR, so a program's contracts hold of the MIR that this reads. What comes after that, and [the runtime](../../../library/wasi), are only tested.

```sh
./wasm.sh setup build/rattle    # once: builds this compiler, and the library's MIR
./wasm.sh tests/programs/hello/src/main.rt build/hello.wasm
wasmedge build/hello.wasm
```

`setup` takes any stage of the compiler and needs the sources that `bootstrap.sh` generates in `build/`. On a fresh checkout, follow the [bootstrap prerequisites](../../../README.md#building-from-source) and use `./bootstrap.sh --stage1` followed by `./wasm.sh setup build/stage1/bootstrap`. This still takes hours. Setup and builds by label use Python 3.10 or later with only its standard library. `wasm.sh` also takes the label of a program that a `BUILD.bazel` has, such as `examples/zlib/compress:compress` or `examples/ray_tracer/demo:demo`.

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
- `arithmetic.rt` and `floats.rt` do what no instruction does, such as 128-bit division and a fused multiply-add.
- `threads.rt` runs threads one at a time. A new thread waits until another one waits for something, or seems to by its atomic operations. Then it runs to its end.

`host.rt` declares all 69 functions that WasmEdge 0.19.0 has in `wasi_snapshot_preview1`. The library's calls reach most of them. A program gets at the others, such as `sock_getaddrinfo`, `fd_renumber` and `proc_raise`, by depending on `//library/wasi` and calling `wasi::host`, as [`tests/wasm/host`](../../../tests/wasm/host/src/main.rs) does for each of them.

WasmEdge has no per-call `MSG_DONTWAIT`. On a blocking socket the runtime sets the descriptor to nonblocking for a single send or receive and restores its flags afterwards. This relies on running one thread at a time. If the descriptor lacks the right to change flags, the call fails before transferring bytes. A vectored message uses one host call for up to 1,024 buffers.

## What is missing

- **Threads that take turns.** A thread that waits for one that waits for it, such as over a full channel, ends the program with a message. If it waits in a loop of its own, it never ends.
- **Stack sizes.** A thread runs on the stack of the one that waits for it. A request exceeding the runtime's linear memory limit fails at spawn. Smaller requests still have no private stack. `wasm.sh` doesn't read a target's `stack_size` either, so pass `--stack-size` where that matters.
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

After `./wasm.sh setup`, run `tests/wasm/check.sh` for the same checks plus the compiled programs and examples. The host test, a small program, both socket tests and four thread stack refusal cases must pass in both interpreter and JIT modes. The reports are in `build/wasm/tests/report.interpreter` and `report.jit`. WABT inspects the generated modules to check that the host test imports every declared function and `hello` needs no sockets. The examples run once in the default mode.

The [GitHub Actions workflow](../../../../.github/workflows/wasmedge.yml) runs the quick checks for pull requests and pushes to `main` affecting Rattle. Start it manually with a Linux x86-64 runner label to also build from source and run the compiled tests. That runner needs Docker and at least 32 GiB of RAM.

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

[`unsupported.txt`](../../../tests/wasm/unsupported.txt) records expected mismatches. An unexpected pass fails the run. Only entries marked `compile:` can accept a compiler rejection, and the diagnostic must match. Only `wait:` entries can accept an execution timeout. Check `build/wasm/tests/report` and the per-test logs in that directory for details.

```sh
tests/wasm/examples.sh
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

The inventory has 1,090 distinct tests, including 191 produced by 31 comprehensions. Three calls to a different rule of the same name in `compiler/` take a prebuilt `program` and are excluded. The inventory measures discovery. Run the same command without `--list` to get execution results.
