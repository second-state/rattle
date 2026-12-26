# Examples for WebAssembly

These five Rattle programs run on [WasmEdge](https://github.com/WasmEdge/WasmEdge). Each uses only the standard library.

## Watch all five demos

[Download the full video (MP4, 1 min 28 s)](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/rattle-wasmedge-demos.mp4) or select a demo to watch it below. We recorded the prebuilt modules running on WasmEdge 0.19.0, edited the timing and added English captions. The videos are silent.

| Start | Demo | Download |
|---|---|---|
| 0:00 | [HTTP server](#a-web-page-and-its-server-in-one-module) | [MP4 · 17 s](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_http.mp4) |
| 0:17 | [Notes app and JSON API](#a-notes-app-with-a-json-api) | [MP4 · 19 s](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/web_demo.mp4) |
| 0:36 | [Calculator](#calculator) | [MP4 · 17 s](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_calc.mp4) |
| 0:53 | [Text tools](#text-tools) | [MP4 · 15 s](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_text.mp4) |
| 1:08 | [Terminal task list](#terminal-task-list) | [MP4 · 20 s](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/wasi_tui.mp4) |

[Copy the previews into a pull request](wasmedge/PR-DEMO.md) or [verify the MP4 downloads with SHA-256](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/videos.sha256).

## Run the prebuilt demos

Install [WasmEdge 0.19.0](https://github.com/WasmEdge/WasmEdge/releases/tag/0.19.0) and put `wasmedge` on your PATH. [Download the ZIP](https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasmedge-demo.zip) or use the commands below. The [release](https://github.com/second-state/rattle/releases/tag/wasmedge-sdk-v1) includes the ZIP checksum.

```sh
curl -fLO https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasmedge-demo.zip
curl -fLO https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasmedge-demo.zip.sha256
sha256sum -c rattle-wasmedge-demo.zip.sha256
unzip rattle-wasmedge-demo.zip
cd rattle-wasmedge-demo
```

<!-- start bundled instructions -->
Both servers listen on all network interfaces and serve one connection at a time without TLS. Use a trusted network and stop each server with Ctrl+C.

### A web page and its server in one module

```sh
wasmedge wasi_http.wasm 18080
```

Open [the text demo](http://127.0.0.1:18080/), type `Hello WasmEdge` and click **Upper case**. The browser posts the text to the Rattle program running in WasmEdge. Watch for `POST /upper` in the terminal. To send the same request from another terminal, run `curl -d 'Hello WasmEdge' http://127.0.0.1:18080/upper`.

![Text transformations in the browser alongside the WasmEdge HTTP request log](wasmedge/wasmedge-http.gif)

### A notes app with a JSON API

```sh
wasmedge --dir public:public:readonly web_demo.wasm 18081 public
```

Open [the notes app](http://127.0.0.1:18081/), add a note and reload the page. Read it back at [`/api/notes`](http://127.0.0.1:18081/api/notes). Remove it in the app and refresh the JSON to see the change. The server keeps notes in memory until it exits. The `--dir` option gives it read-only access to the bundled web assets.

![Adding, reloading and removing notes updates the list in the browser and the JSON returned by the API](wasmedge/wasmedge-notes.gif)

### Calculator

```sh
wasmedge wasi_calc.wasm eval "2 * (3 + 4) ^ 2 - 10 / 4"
wasmedge wasi_calc.wasm primes 30
wasmedge wasi_calc.wasm fib 186
wasmedge wasi_calc.wasm fib 187
```

The expression evaluates to `95.5`. The calculator lists the ten primes below 30. Fibonacci number 186 fits in an unsigned 128-bit integer and 187 exceeds the limit.

![The calculator evaluates an expression, lists primes and reports overflow for Fibonacci number 187](wasmedge/wasmedge-calc.gif)

### Text tools

```sh
echo "Hello, WasmEdge" | wasmedge wasi_text.wasm reverse
echo "Never odd or even" | wasmedge wasi_text.wasm palindrome
echo "red blue red gold blue red" | wasmedge wasi_text.wasm words
```

The first command prints `egdEmsaW ,olleH`. The second recognizes a palindrome, ignoring spaces and case. The last lists words by frequency, starting with `3 red`.

![Piping text into WasmEdge to reverse a line, check a palindrome and count words](wasmedge/wasmedge-text.gif)

### Terminal task list

```sh
wasmedge wasi_tui.wasm
```

Enter `add Record a demo`, `done 3` and `done 4` on separate lines. The progress bar fills as you finish the tasks. Enter `clear` to remove completed tasks and `quit` to exit.

![The terminal task list redraws the progress bar as tasks are added, completed and cleared](wasmedge/wasmedge-tui.gif)
<!-- end bundled instructions -->

## Compile with the prebuilt SDK

On Linux x86-64 with AVX2, use the [SDK](https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasm-linux-x86_64.tar.gz) to compile a program without bootstrapping Rattle. You need Bash, GNU coreutils, awk, Python 3.10+ and WasmEdge 0.19.0. The last command prints `hello`.

```sh
url=https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1
curl -fLO "$url/rattle-wasm-linux-x86_64.tar.gz"
curl -fLO "$url/rattle-wasm-linux-x86_64.tar.gz.sha256"
sha256sum -c rattle-wasm-linux-x86_64.tar.gz.sha256
tar -xzf rattle-wasm-linux-x86_64.tar.gz
cd rattle-wasm-linux-x86_64
./wasm.sh hello.rt hello.wasm
wasmedge hello.wasm
```

Replace `hello.rt` with your own single-file program or [build any of the five included demos](../tests/wasm/SDK.md). The SDK skips proofs. Use it with trusted code only.

### In Docker

On another machine, such as a Mac with Apple silicon, [an image](wasmedge/Dockerfile) holds the SDK and WasmEdge 0.19.0, and Docker emulates x86-64 for it. From the repository's root, build it once. It checks the SHA-256 of both downloads.

```sh
docker build --platform linux/amd64 -t rattle-wasm-sdk rattle/examples/wasmedge
```

The image's command is the SDK's `wasm.sh`, and a path counts from `/src`. So from the folder of your program:

```sh
docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" -v "$PWD:/src" rattle-wasm-sdk hello.rt hello.wasm
wasmedge hello.wasm        # on your own machine
```

A label names one of the demos that the SDK has the sources of, as in `examples/wasi_calc:wasi_calc /src/calc.wasm`. The image's WasmEdge checks that a module is valid WebAssembly 2.0, and runs it if yours has none:

```sh
docker run --rm --platform linux/amd64 -v "$PWD:/src" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 hello.wasm
docker run --rm --platform linux/amd64 -v "$PWD:/src" --entrypoint wasmedge rattle-wasm-sdk hello.wasm
```

A valid module is a well-formed one. It says nothing of what the program does, which is what [the proofs](#source-and-proofs) are for.

## Verified Hello World

The [source](verified_hello.rt) asks to write `Hello, World!\n` to stdout once and returns 0. From `rattle/`, use the compiler from [source setup](#build-from-source) and AnTT at `build/cargo/release/antt` or set `ANTT` to its path.

```sh
./wasm.sh verify-mir examples/verified_hello.rt build/verified_hello.wasm
./wasm.sh recheck-mir examples/verified_hello.rt build/verified_hello.wasm
wasmedge build/verified_hello.wasm
```

With a working stdout you should see `Hello, World!`. The [AnTT certificate](../compiler/backend/wasm/refinement/README.md#check-hello-world) ties the complete Wasm file to the MIR write request and exit status. A short write or error still leads to exit 0. The program never retries. Source contracts and WasmEdge itself are outside this proof.

To run it without a compiler, download the **verified-hello** artifact from a successful [WasmEdge workflow run](https://github.com/second-state/rattle/actions/workflows/wasmedge.yml), unpack it and run `wasmedge verified_hello.wasm`. The adjacent `.proof.json` records the inputs and verdict. Rechecking requires a source checkout at that revision.

## Retry short writes

[This version](verified_write_all.rt) uses `std::io::write_all(1, bytes)`. It retries the remaining bytes after a short write and the same bytes after an interruption. It exits with 0 when the host has acknowledged every byte. Zero progress and other errors give status 1.

```sh
./wasm.sh verify-write-all examples/verified_write_all.rt build/verified_write_all.wasm
./wasm.sh recheck-write-all examples/verified_write_all.rt build/verified_write_all.wasm
wasmedge build/verified_write_all.wasm
wasmedge build/verified_write_all.wasm > /dev/full  # Linux, expect status 1
```

The **verified-write-all** workflow artifact contains the module and its report. AnTT checks the exact bytes against the [descriptor write contract](../compiler/backend/wasm/refinement/README.md#check-write_all). This assumes the library contract and cleanup behavior. It leaves the library's MIR execution and the buffered `stdout().write_all()` path outside the proof. A host that blocks or repeatedly interrupts the call can prevent termination.

## Handlers in a Rust web server

[`axum_host`](axum_host/README.md) is a web server in Rust, on [axum](https://github.com/tokio-rs/axum), whose request handlers are Rattle functions. axum does the routing, and each route calls one Rattle function, which is a program in one file and a module of its own. The [image above](#in-docker) compiles the handlers. Cargo then links WasmEdge into the server with the [WasmEdge Rust SDK](https://github.com/WasmEdge/wasmedge-rust-sdk) 0.19.0, and embeds the modules.

```sh
cd examples/axum_host
./build-wasm.sh            # Rattle to WebAssembly, in Docker
cargo run --release        # the server, with WasmEdge and the modules in it
curl http://127.0.0.1:3000/fib/186
curl -d 'Hello, WasmEdge' http://127.0.0.1:3000/upper
```

The handlers are crates of plain Rattle inside the Cargo package. Each has a contract that says what it returns, and [Bazel builds a crate only if its contract is proved](axum_host/README.md#checking-the-proofs). Each request runs one handler's `main` in a fresh instance, whose argument or standard input is the request's and whose standard output is the answer.

## Source and proofs

The table describes what Bazel checks in the native build. The SDK and `wasm.sh` skip proof checking for all five demos.

| Example | What it is | Proofs |
|---|---|---|
| [`wasi_calc`](wasi_calc/README.md) | A command-line calculator in plain Rattle: an expression parser, Fibonacci numbers in 128 bits, a prime sieve, statistics | Proved: no overflow and no bad index, and `fibonacci` against a specification |
| [`web`](web/README.md) | An HTTP framework in the style of Axum, with a demonstration: routes with parameters, JSON, hooks, and folders of files | Its check of file paths is proved. The rest is proved safe |
| [`wasi_text`](wasi_text/src/main.rs) | Text tools on the standard input: case, reversal, ROT13, palindromes, counts, the most frequent words | Not checked on build: the [Rust dialect](../tests/dialect/README.md) |
| [`wasi_http`](wasi_http/src/main.rs) | A small HTTP server in one file, on `std::net::TcpListener`, that also serves a page whose form calls it | The same |
| [`wasi_tui`](wasi_tui/src/main.rs) | A text interface in the terminal: a list of tasks, drawn with ANSI escape sequences | The same |

Rattle proves contracts about MIR, the compiler's intermediate representation. For a verified build without foreign code, the [native backend theorem](../compiler/backend/refinement/README.md) carries those guarantees to the executable under the x86-64/Linux model. The [trusted base](../docs/THREAT_MODEL.md#what-is-trusted) includes source-to-MIR translation and the compiler binary. Programs with foreign code have guarantees only at the MIR level and rely on the foreign functions' contracts.

The WebAssembly backend and WASI runtime have no general theorem carrying these guarantees to the five demo modules. Their Wasm builds are tested on WasmEdge. In plain Rattle (`.rt`) an overflow or a bad index is a proof obligation with no runtime check. In the dialect (`.rs`), both panic.

## Build from source

From `rattle/`, follow the [bootstrap prerequisites](../README.md#building-from-source). If you already have the full compiler, use `./wasm.sh setup build/rattle` in place of the first two commands.

```sh
./bootstrap.sh --stage1
./wasm.sh setup build/stage1/bootstrap
./wasm.sh examples/wasi_calc:wasi_calc wasi_calc.wasm
./wasm.sh examples/wasi_http:wasi_http wasi_http.wasm
./wasm.sh examples/web/demo:web_demo web_demo.wasm
./wasm.sh examples/wasi_text:wasi_text wasi_text.wasm
./wasm.sh examples/wasi_tui:wasi_tui wasi_tui.wasm
```

For the notes app, the web assets are in the source tree. Run `wasmedge --dir public:examples/web/demo/public:readonly web_demo.wasm 18081 public` from `rattle/`.

[`tests/wasm/examples.sh`](../tests/wasm/examples.sh) compiles and tests all of them. On a machine that isn't x86-64 Linux, [a container](../compiler/backend/wasm/README.md#on-another-machine) runs these commands.

## What a module can show

- **A terminal** gets whatever the program writes, so colors, boxes and a screen that is redrawn all work. WASI preview 1 can't switch the terminal to raw mode, so the program reads whole lines: it can't react to a single key or to the mouse.
- **A window** isn't something WASI has. A module shows a graphical interface by serving it: `wasi_http` sends a page, and the page's script calls the module back.

## Limits to know

- Threads run one at a time. The server answers one connection at a time, and a thread that `std::thread::spawn` starts runs to its end once another thread waits.
- WasmEdge interprets a module unless it is compiled first, which makes it far faster: `--run-mode jit` does that as it starts, and `wasmedge compile` ahead of time.
- Sockets are WasmEdge's extension to WASI, so a module that uses them runs only there.
- A file is reached only under a folder that the host passes, as in `wasmedge --dir .:. module.wasm`.
