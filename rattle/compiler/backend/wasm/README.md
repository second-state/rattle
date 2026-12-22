# The WebAssembly backend

`wasm_backend` compiles a whole program's MIR to one WebAssembly module for WASI preview 1 (`wasm32-wasi`). The `wasm` step of `rattle` runs it, and so does the smaller program `rattle-wasm` in [`cli/wasm`](../../cli/wasm). The module is tested with [WasmEdge](https://github.com/WasmEdge/WasmEdge).

**No theorem covers it.** Nothing here has a contract or a proof, which is why the step needs `--unproved`. The crate is in the [Rust dialect](../../../tests/dialect/README.md).

## Building a program

Every crate of the program is compiled to MIR as usual, and so is the support crate [`library/wasi`](../../../library/wasi), which has to be among `--library-crates`. The step takes all of those files:

```
rattle mir  --crate-name hello --library-crates core,os,access,heap,global,alloc,std,wasi ... hello/src/main.rt
rattle wasm --unproved --crate-name hello --output hello.wasm hello.mir std.mir alloc.mir ... core.mir wasi.mir
wasmedge --dir .:. hello.wasm arguments
```

The library is not compiled for another target. It asks for Linux's system calls on every target, by name, and `library/wasi` answers those that WASI can: the files, the clocks, random bytes, the arguments and the environment. Any other call returns `ENOSYS`, as a kernel that lacks it would.

## How a program is compiled

MIR keeps its generic functions, and passes each type as a table when the program runs. WebAssembly can't run code for a type whose size it doesn't know, so the backend starts from `main` and compiles each function once for each set of generic arguments that is reached. A program that needs unboundedly many of them doesn't compile.

| MIR | WebAssembly |
|---|---|
| A `bool`, an integer of up to 64 bits, a pointer, a float | One value. A narrower integer is kept extended in an `i32`. |
| `usize`, `isize`, a pointer | **64 bits**, as on the other target, so layouts and constants are the same. An address is wrapped to 32 bits where memory is read or written. |
| Any other value that has a size | Bytes in the function's frame in linear memory, passed by address. A result of this kind is written through an address that the caller passes first. |
| A function pointer | An index into the one table of functions. Null is 0, which holds nothing. |
| A witness table | Rows of 16 bytes: the pointer to method `i`, and the table of part `i`. |
| A type's table | Its size and its alignment. |
| A static | Data after the stack. |
| A thread local | A region between the stack and the data. A spawned thread gets its own: [see below](#what-differs-from-the-other-target). |
| A block, a loop, a switch | `block`, `loop` and `br`, since MIR's control flow is structured too. |

Memory is laid out as 1024 unused bytes (which `library/wasi` uses as scratch space), the stack, the thread locals, the data, and then the pages that `memory.grow` adds. Global 0 is the stack pointer. A function that would leave the stack aborts.

## What differs from the other target

- **An abort exits with a status** in place of a signal: 132 after a panic, and 133 for a stack, heap, type or table overflow. Those are the statuses that a shell gives for `SIGILL` and `SIGTRAP`.
- **There is one thread.** A spawned thread's work runs at once, to its end, before the spawn returns. While it runs, the thread locals are zeros of its own, and the spawner's are set aside. It runs on the spawner's stack, so its stack size only decides whether it starts: one of 4 GiB or more doesn't. A wait that only another thread could end stops the program with status 133, so two threads that hand work back and forth don't run.
- **Memory ends at 4 GiB,** and a program with no end of generic instances, which the other target builds as it runs, isn't built: the step stops after 150,000 of them.
- **`mul_add` is computed by `library/wasi`,** rounded once as on the other target, since WebAssembly has no instruction for it.
- **A 128-bit integer becomes a 32-bit float by way of a 64-bit one,** which can round twice.

## What is compiled another way

- **A `dyn`'s witness** (`WithWitness`) is opened by comparing its table with each table of that trait in the program, and running the body compiled for the one it is.
- **A coroutine** (`Entry::Resume`), so `async` and `gen`, starts again by passing over the statements before its label.
- **SIMD** (`Statement::Vector`) is computed one lane at a time, in memory.
- **A generic method of a `dyn`** is found the same way: its table is compared with each of the trait's, and each has its own instance of the method.

## What isn't supported yet

A function that uses one of these still compiles, to code that aborts with status 133 where the feature is used. The step prints a warning for each.

- Foreign functions: `extern "C"`, C function pointers and `cc_deps`.
- A funnel shift or a widening product of 128 bits.
- A constant read through a `dyn` outside the body that opens it.

## The files

| File | What it has |
|---|---|
| `lib.rs` | `build`, the list of instances to compile, and the module's sections |
| `state.rs` | What the module shares: types and layouts, instances, the function table, the data, WASI's imports |
| `function.rs` | One instance: its frame, statements, calls and places |
| `values.rs` | Operators and casts on scalars, and values in memory |
| `wide.rs` | 128-bit integers, which `library/wasi` computes |
| `intrinsics.rs` | The intrinsics and the system calls |
| `statics.rs` | Each static's first value, and the witness tables |
| `vectors.rs` | SIMD, one lane at a time |
| `emit.rs` | The binary format |
