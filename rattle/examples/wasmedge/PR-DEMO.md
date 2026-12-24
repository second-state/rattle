## Try Rattle on WasmEdge

This [Rattle HTTP server](https://github.com/second-state/rattle/blob/wasmedge-demo-v1/rattle/examples/wasi_http/src/main.rs) serves a page and handles its requests from a single WebAssembly module. The browser sends the text to WasmEdge, where the Rattle program transforms it.

With [WasmEdge 0.19.0](https://github.com/WasmEdge/WasmEdge/releases/tag/0.19.0) installed, [download the demos](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/rattle-wasmedge-demo.zip) and run the following on a trusted network. The server listens on all interfaces.

```sh
unzip rattle-wasmedge-demo.zip
cd rattle-wasmedge-demo
wasmedge wasi_http.wasm 18080
```

Open [the demo](http://127.0.0.1:18080/), enter `Hello WasmEdge` and click **Upper case**. Look for `HELLO WASMEDGE` in the browser and `POST /upper` in the terminal. Press Ctrl+C to stop the server.

<img src="https://raw.githubusercontent.com/second-state/rattle/wasmedge-demo-v1/rattle/examples/wasmedge/wasmedge-http.gif" width="520" alt="The browser sends four text transformations to a Rattle server running in WasmEdge.">

[Explore the notes API, calculator, text tools and terminal task list](https://github.com/second-state/rattle/blob/wasmedge-demo-v1/rattle/examples/WASM.md). The WebAssembly backend is experimental and the generated modules are outside the scope of Rattle's proofs.
