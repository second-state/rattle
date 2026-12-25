# Rattle to WebAssembly on Linux x86-64

This research preview includes the compiler, precompiled libraries, a sample
program and sources for five demos and for a crate of exported functions. Use Bash, GNU coreutils, awk and Python
3.10+ on Linux x86-64 with AVX2. Install [WasmEdge 0.19.0](https://github.com/WasmEdge/WasmEdge/releases/tag/0.19.0)
to run the results. No Rust, Bazel or bootstrap build is required.

From this directory, compile and run the sample. It prints `hello`.

```sh
./wasm.sh hello.rt hello.wasm
wasmedge hello.wasm
```

Pass the path to your own single-file Rattle program in place of `hello.rt`.
The driver also reads BUILD labels for the bundled examples.

```sh
./wasm.sh examples/wasi_calc:wasi_calc calc.wasm
wasmedge calc.wasm eval "2 * (3 + 4) ^ 2 - 10 / 4"
./wasm.sh examples/wasi_text:wasi_text text.wasm
echo "Hello, WasmEdge" | wasmedge --log-level error --run-mode jit text.wasm reverse
./wasm.sh examples/wasi_tui:wasi_tui tasks.wasm
wasmedge tasks.wasm
```

Type `quit` to leave the task list. To serve a web app, run one pair of
commands at a time. Both servers listen on all interfaces over plain HTTP.
Use a trusted network and stop each with Ctrl+C.

```sh
./wasm.sh examples/wasi_http:wasi_http http.wasm
wasmedge http.wasm 18080
```

Open [the text demo](http://127.0.0.1:18080/) or try the notes app at
[port 18081](http://127.0.0.1:18081/) after starting it below.

```sh
./wasm.sh examples/web/demo:web_demo notes.wasm
wasmedge --dir public:examples/web/demo/public:readonly notes.wasm 18081 public
```

A host can also call a function by its name, with no `main` in the crate.
`--export` takes the function's name, once for each. Here `fibonacci` gives an
`Option<u128>`, which is four numbers: 1 for `Some`, one that is unused, then
the low and the high half of the value, so this prints 1, 0, 55 and 0.

```sh
./wasm.sh examples/axum_host/handlers:handlers handlers.wasm --export fibonacci --export upper
wasmedge --reactor handlers.wasm fibonacci 10
```

The [backend guide](https://github.com/second-state/rattle/blob/main/rattle/compiler/backend/wasm/README.md#exported-functions)
has the types a host passes and gets.

The driver skips proofs. Neither the Wasm backend nor the WASI runtime has a
proof. Use trusted sources only. Threads run serially and the web examples
require WasmEdge sockets. See the [backend guide](https://github.com/second-state/rattle/blob/main/rattle/compiler/backend/wasm/README.md)
for limits and source builds.
