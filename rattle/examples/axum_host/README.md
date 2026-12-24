# `axum_host`: Rattle handlers in a Rust web server

An [axum](https://github.com/tokio-rs/axum) server in ordinary Rust whose requests are answered by Rattle programs. [WasmEdge](https://github.com/WasmEdge/WasmEdge) is linked into the server with the [WasmEdge Rust SDK](https://github.com/WasmEdge/wasmedge-rust-sdk) 0.19.0, and so are the two WebAssembly modules. One command builds and starts all of it:

```sh
cargo run --release        # from rattle/examples/axum_host
```

The first build downloads WasmEdge 0.19.0 as a static library, checks its SHA-256 and links it in. You need neither a WasmEdge installation nor the Rattle compiler, since the compiled modules are in [`wasm/`](wasm). Open [http://127.0.0.1:3000/](http://127.0.0.1:3000/) for a page that calls both handlers, or use `curl`:

```sh
curl 'http://127.0.0.1:3000/calc/eval?q=2*(3%2B4)^2-10/4'     # 2*(3+4)^2-10/4 = 95.5
curl 'http://127.0.0.1:3000/calc/fib?q=186'                   # fib(186) = 332825110087067562321196029789634457848
curl 'http://127.0.0.1:3000/calc/fib?q=187'                   # 400: fib(187) doesn't fit in 128 bits
curl 'http://127.0.0.1:3000/api/hello?name=Rattle'            # Hello, Rattle, from Rattle on WasmEdge.
curl -d 'red blue red gold blue red' http://127.0.0.1:3000/api/words
curl -d 'Hello WasmEdge' http://127.0.0.1:3000/api/upper      # HELLO WASMEDGE
```

Pass another address as the first argument, as in `cargo run --release -- 0.0.0.0:8080`. The server speaks plain HTTP, so use a trusted network.

| What you need | Why |
|---|---|
| Rust 1.87 or later | `std::io::pipe` |
| macOS on Apple silicon, or Linux on x86-64 or AArch64 | The platforms that the SDK's `bundled` feature has a static WasmEdge for |
| On Linux, `libclang-dev`, `libzstd-dev` and `libfmt-dev` (Debian's names) | The SDK generates its bindings with `bindgen`, and the static library needs the other two |
| Network access on the first build | Cargo's crates and the WasmEdge archive |

## The routes

| Route | Module | Rattle source | Proofs |
|---|---|---|---|
| `GET /calc/{eval,fib,primes,stats}?q=..` | `wasm/wasi_calc.wasm` | [`../wasi_calc/src/main.rt`](../wasi_calc/src/main.rt) | [Bazel checks them](../wasi_calc/README.md#what-is-proved) in the native build: no overflow, no bad index, and `fibonacci` against its specification |
| Any method on `/api/{route}` | `wasm/api.wasm` | [`handlers/api.rs`](handlers/api.rs), in the [Rust dialect](../../tests/dialect/README.md) | None are checked. An overflow or a bad index aborts the module, which the server answers with 500 |

The Rattle handler routes `/api/hello`, `/upper`, `/reverse`, `/count` and `/words` itself, and answers 404 or 405 for the rest.

## How a request reaches Rattle

A Rattle program compiles to a WASI command: a module that exports `_start` and `memory`, and nothing else. So a request is one run of a program's `main`, as with CGI.

1. axum takes the request, and refuses a body of more than 64 KiB.
2. [`run`](src/main.rs) makes three pipes and a WASI instance over them with `WasiModule::create_with_fds`. The arguments are the request: `api METHOD PATH QUERY`, or the calculator's own command line. The body is the standard input.
3. It instantiates the module in a new `Store` and `Vm`, and calls `_start`.
4. The answer is what the program wrote to its standard output. The calculator's status says whether its answer is an error, and the handler writes the HTTP status and the content type as its first two lines.

Each request gets a fresh instance, with its own linear memory, so no state passes from one request to the next. An instance is given no directory, no environment variable and no socket. The modules are read and validated once, when the server starts. A request takes about 1.5 ms on an Apple M-series laptop, in WasmEdge's interpreter.

## Rebuilding the modules

The Rattle compiler runs on x86-64 Linux, so [`build-wasm.sh`](build-wasm.sh) runs the [prebuilt SDK in Docker](../wasmedge/Dockerfile), which emulates that on other machines. It takes a few seconds once the image is built.

```sh
./build-wasm.sh            # after a change to handlers/api.rs or ../wasi_calc/src/main.rt
cargo run --release
```

To try the handler without the server, run it as WasmEdge's command line would:

```sh
echo 'red blue red' | wasmedge wasm/api.wasm POST /words
```

## What this does and doesn't show

- **The calculator's source is proved, and its module is not.** The SDK skips proofs, and [no theorem covers the WebAssembly backend](../WASM.md#source-and-proofs) for a program of this size. The module is a tested translation of source whose proofs Bazel checks in the native build.
- **WasmEdge confines a module whatever its source does.** A module reaches the host only through the WASI calls that the server grants, which here are the three pipes. This is isolation, and no claim that the module computes the right answer.
- **Nothing stops a module that doesn't end.** It keeps one of the eight threads that run modules. `Vm::run_func_with_timeout` exists on Linux with glibc only, so this example doesn't use it.
- **The modules run interpreted.** The SDK also has an `aot` feature, which this example doesn't turn on.
