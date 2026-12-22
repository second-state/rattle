# Examples for WebAssembly

Four programs that are written for the `wasm32-wasi` target and run in [WasmEdge](https://github.com/WasmEdge/WasmEdge). Each is one file, and uses only the standard library.

| Example | What it is |
|---|---|
| [`wasi_calc`](wasi_calc/src/main.rs) | A command-line calculator: an expression parser, Fibonacci numbers in 128 bits, a prime sieve, statistics on floats |
| [`wasi_text`](wasi_text/src/main.rs) | Text tools on the standard input: case, reversal, ROT13, palindromes, counts, the most frequent words |
| [`wasi_http`](wasi_http/src/main.rs) | An HTTP server on `std::net::TcpListener`. Its business logic is one function, `answer`. It also serves a page whose form calls it, which is the way to give a module a graphical interface |
| [`wasi_tui`](wasi_tui/src/main.rs) | A text interface in the terminal: a list of tasks, drawn with ANSI escape sequences |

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

- There is one thread. The server answers one connection at a time, and `std::thread::spawn` runs its closure at once.
- WasmEdge interprets a module unless it was compiled ahead of time. `wasmedge compile module.wasm module_aot.wasm` takes a few seconds and makes one that runs far faster: counting the primes below 3,000,000 with `wasi_calc` took 27 s interpreted and 0.4 s after it.
- Sockets are WasmEdge's extension to WASI, so a module that uses them runs only there.
- A file is reached only under a folder that the host passes, as in `wasmedge --dir .:. module.wasm`.
