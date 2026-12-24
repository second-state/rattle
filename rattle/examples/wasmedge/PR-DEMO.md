## Try Rattle on WasmEdge

[Download all five demos in one video (MP4, 1 min 28 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/rattle-wasmedge-demos.mp4) or watch the previews below. The recordings show two web apps and three terminal programs running on WasmEdge 0.19.0.

The [Rattle HTTP server](https://github.com/second-state/rattle/blob/wasmedge-demo-v1/rattle/examples/wasi_http/src/main.rs) serves the page and handles its requests from a single WebAssembly module. Watch the terminal as the browser sends each request.

<img src="https://raw.githubusercontent.com/second-state/rattle/main/rattle/examples/wasmedge/wasmedge-http.gif" width="800" alt="The browser sends four text transformations to a Rattle server running in WasmEdge. The terminal shows each POST.">

[Download HTTP server (MP4, 17 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_http.mp4)

<details>
<summary>Notes app and JSON API · 19 s</summary>

<img src="https://raw.githubusercontent.com/second-state/rattle/main/rattle/examples/wasmedge/wasmedge-notes.gif" width="800" alt="The browser adds, reloads and removes notes while the server log and JSON response update.">

[Download Notes app and JSON API (MP4, 19 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/web_demo.mp4)

</details>

<details>
<summary>Calculator · 17 s</summary>

<img src="https://raw.githubusercontent.com/second-state/rattle/main/rattle/examples/wasmedge/wasmedge-calc.gif" width="800" alt="The calculator evaluates an expression, finds primes and checks which Fibonacci numbers fit in 128 bits.">

[Download Calculator (MP4, 17 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_calc.mp4)

</details>

<details>
<summary>Text tools · 15 s</summary>

<img src="https://raw.githubusercontent.com/second-state/rattle/main/rattle/examples/wasmedge/wasmedge-text.gif" width="800" alt="The text filter reverses a line, detects a palindrome and counts words from standard input.">

[Download Text tools (MP4, 15 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_text.mp4)

</details>

<details>
<summary>Terminal task list · 20 s</summary>

<img src="https://raw.githubusercontent.com/second-state/rattle/main/rattle/examples/wasmedge/wasmedge-tui.gif" width="800" alt="The terminal redraws the task list and progress bar as tasks are added, completed and cleared.">

[Download Terminal task list (MP4, 20 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_tui.mp4)

</details>

### Run the HTTP server

With [WasmEdge 0.19.0](https://github.com/WasmEdge/WasmEdge/releases/tag/0.19.0) installed, [download the demos](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/rattle-wasmedge-demo.zip) and run the following on a trusted network. The server listens on all interfaces.

```sh
unzip rattle-wasmedge-demo.zip
cd rattle-wasmedge-demo
wasmedge wasi_http.wasm 18080
```

Open [the demo](http://127.0.0.1:18080/), enter `Hello WasmEdge` and click **Upper case**. Look for `HELLO WASMEDGE` in the browser and `POST /upper` in the terminal. Press Ctrl+C to stop the server.

[Run the other four examples](https://github.com/second-state/rattle/blob/main/rattle/examples/WASM.md#run-the-prebuilt-demos). The WebAssembly backend is experimental and the generated modules are outside the scope of Rattle's proofs.
