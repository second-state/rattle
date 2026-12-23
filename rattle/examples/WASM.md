# Examples for WebAssembly

Programs that are written for the `wasm32-wasi` target and run in [WasmEdge](https://github.com/WasmEdge/WasmEdge). Each uses only the standard library.

| Example | What it is | Proofs |
|---|---|---|
| [`wasi_calc`](wasi_calc/README.md) | A command-line calculator in plain Rattle: an expression parser, Fibonacci numbers in 128 bits, a prime sieve, statistics | Proved: no overflow and no bad index, and `fibonacci` against a specification |
| [`web`](web/README.md) | An HTTP framework in the style of Axum, with a demonstration: routes with parameters, JSON, hooks, and folders of files | Its check of file paths is proved. The rest is proved safe |
| [`wasi_text`](wasi_text/src/main.rs) | Text tools on the standard input: case, reversal, ROT13, palindromes, counts, the most frequent words | Not checked on build: the [Rust dialect](../tests/dialect/README.md) |
| [`wasi_http`](wasi_http/src/main.rs) | A small HTTP server in one file, on `std::net::TcpListener`, that also serves a page whose form calls it | The same |
| [`wasi_tui`](wasi_tui/src/main.rs) | A text interface in the terminal: a list of tasks, drawn with ANSI escape sequences | The same |

A proof is about the source, and about the x86-64 executable that Bazel links. No theorem covers the WebAssembly backend, so a module is a tested translation of proved code. In plain Rattle (`.rt`) an overflow or a bad index is a goal for a proof, and nothing checks it as the program runs, so build such a program with Bazel before trusting its module. In the dialect (`.rs`), both panic.

```sh
./wasm.sh setup build/rattle    # once
./wasm.sh examples/wasi_calc:wasi_calc wasi_calc.wasm
./wasm.sh examples/wasi_http:wasi_http wasi_http.wasm
./wasm.sh examples/wasi_text:wasi_text wasi_text.wasm
./wasm.sh examples/wasi_tui:wasi_tui wasi_tui.wasm
```

[`tests/wasm/examples.sh`](../tests/wasm/examples.sh) compiles and tests all of them. On a machine that isn't x86-64 Linux, [a container](../compiler/backend/wasm/README.md#on-another-machine) runs these commands.

```sh
wasmedge wasi_calc.wasm eval "2 * (3 + 4) ^ 2 - 10 / 4"      # 95.5
wasmedge wasi_calc.wasm fib 150
echo "Hello, wide World" | wasmedge wasi_text.wasm reverse
wasmedge wasi_http.wasm 8080 &
curl -d 'some text' http://127.0.0.1:8080/echo
wasmedge wasi_tui.wasm
```

## What a module can show

- **A terminal** gets whatever the program writes, so colors, boxes and a screen that is redrawn all work. WASI preview 1 can't switch the terminal to raw mode, so the program reads whole lines: it can't react to a single key or to the mouse.
- **A window** isn't something WASI has. A module shows a graphical interface by serving it: `wasi_http` sends a page, and the page's script calls the module back.

## Limits to know

- Threads run one at a time. The server answers one connection at a time, and a thread that `std::thread::spawn` starts runs to its end once another thread waits.
- WasmEdge interprets a module unless it is compiled first, which makes it far faster: `--run-mode jit` does that as it starts, and `wasmedge compile` ahead of time.
- Sockets are WasmEdge's extension to WASI, so a module that uses them runs only there.
- A file is reached only under a folder that the host passes, as in `wasmedge --dir .:. module.wasm`.
