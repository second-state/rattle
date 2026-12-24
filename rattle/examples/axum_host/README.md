# `axum_host`: verified Rattle handlers in a Rust web server

A web server in Rust, on [axum](https://github.com/tokio-rs/axum), whose request handlers are Rattle functions. The Rust code has no handler of its own: it passes every request to a WebAssembly module that the Rattle compiler wrote, and sends back the module's answer. [WasmEdge](https://github.com/WasmEdge/WasmEdge) is linked into the server with the [WasmEdge Rust SDK](https://github.com/WasmEdge/wasmedge-rust-sdk) 0.19.0, and so is the module. It takes two steps, from this folder.

**1. Compile the Rattle handlers to WebAssembly.** The Rattle compiler runs on x86-64 Linux, so it runs in Docker, which emulates that on other machines. The first command builds [an image](../wasmedge/Dockerfile) with the prebuilt Rattle compiler, once. The second compiles [`handlers/src/main.rt`](handlers/src/main.rt) in a few seconds.

```sh
docker build --platform linux/amd64 -t rattle-wasm-sdk ../wasmedge
docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" -v "$PWD:/src" \
    rattle-wasm-sdk handlers/src/main.rt handlers.wasm
```

[`./build-wasm.sh`](build-wasm.sh) runs these two commands, and checks that the module is valid.

**2. Build the server with Cargo, and run it.** Cargo downloads WasmEdge 0.19.0 as a static library, checks its SHA-256 and links it into the server. It also puts `handlers.wasm` from the first step into the executable, so the result is one file that needs no WasmEdge installation.

```sh
cargo run --release
```

If the first step hasn't run, this stops with `couldn't read src/../handlers.wasm`. Open [http://127.0.0.1:3000/](http://127.0.0.1:3000/) for a page that calls each handler, or use `curl`:

```sh
curl http://127.0.0.1:3000/fib/186                               # fib(186) = 332825110087067562321196029789634457848
curl http://127.0.0.1:3000/fib/187                               # 400: fib(187) doesn't fit in 128 bits
curl -d 'Hello, WasmEdge' http://127.0.0.1:3000/upper            # HELLO, WASMEDGE
curl -d 'Hello, WasmEdge' http://127.0.0.1:3000/reverse          # egdEmsaW ,olleH
curl --data-binary $'one\ntwo\n' http://127.0.0.1:3000/lines     # 2
```

The first step compiles the handlers without checking their proofs. [Checking the proofs](#checking-the-proofs) is a separate step, with Bazel.

Pass another address as the first argument, as in `cargo run --release -- 0.0.0.0:8080`. The server speaks plain HTTP, so use a trusted network.

| What you need | Why |
|---|---|
| Docker | The Rattle compiler, in the first step |
| Rust 1.87 or later | `std::io::pipe` |
| macOS on Apple silicon, or Linux on x86-64 or AArch64 | The platforms that the SDK's `bundled` feature has a static WasmEdge for |
| On Linux, `libclang-dev`, `libzstd-dev` and `libfmt-dev` (Debian's names) | The SDK generates its bindings with `bindgen`, and the static library needs the other two |
| Network access on the first build | Cargo's crates and the WasmEdge archive |

## The handlers, and what is proved of each

The handlers are in [`handlers/src/main.rt`](handlers/src/main.rt). Each has a contract, which says what it returns in terms of a definition in [`handlers/specs/Lib.antt`](handlers/specs/Lib.antt).

| Route | Rattle function | Its contract |
|---|---|---|
| `GET /fib/INDEX` | `fibonacci(index: u32) -> Option<u128>` | A number that it gives is `specs.fib index`, and it gives `None` only if `2 ^ 128 ≤ specs.fib index` |
| `POST /upper` | `upper(text: &[u8]) -> Vec<u8>` | `result ≡ specs.upper text.now`: each lower-case ASCII letter as its capital, and every other byte as it is |
| `POST /reverse` | `reversed(text: &[u8]) -> Vec<u8>` | `result ≡ specs.backwards text.now`: the bytes from the last to the first |
| `POST /lines` | `count(text: &[u8], wanted: u8) -> usize` | `result ≡ specs.count wanted text.now`: how many of the bytes are the wanted one, here a line's end |

All four are `#[total]`, so the proof also says that they don't panic and that they end. For the rest of the crate, which is `route` and `main`, the proof says that it has no undefined behavior, and so no overflow and no index out of bounds. It makes no claim about which handler `route` picks or about what `main` reads and writes, so those are tested.

For example, this is `upper` with its contract, and the definition that the contract names:

```rattle
#[total]
fn upper(text: &[u8]) -> Vec<u8>
    ensures { result ≡ specs.upper text.now }
```

```antt
abbrev pub upper_byte : ℕ → ℕ
upper_byte byte = cond (leb 97 byte && leb byte 122) (byte - 32) byte

abbrev pub upper : List ℕ → List ℕ
upper [] = []
upper (byte ∷ rest) = upper_byte byte ∷ upper rest
```

## Checking the proofs

Bazel checks them, with the full Rattle compiler at `build/rattle`, which has to be [bootstrapped](../../README.md#building-from-source) first. A build fails unless every proof checks. From `rattle/` on x86-64 Linux:

```sh
bazel build //examples/axum_host/handlers                  # fails unless every proof checks
bazel run //examples/axum_host/handlers:handlers.dev       # seconds: prints each goal that is still open
```

The Rattle compiler runs on x86-64 Linux only, so on another machine, such as a Mac, the same commands run in [the build container](../../tests/wasm/container/run.sh), which Docker emulates:

```sh
tests/wasm/container/run.sh env USER=rattle bazel build //examples/axum_host/handlers
```

The first build also checks the proofs of the standard library, which took 11 minutes in the container on an Apple M-series laptop. After that, a build of this crate takes about 25 seconds. A build that passes ends like this, and prints nothing about the proofs:

```
Target //examples/axum_host/handlers:handlers up-to-date:
  bazel-bin/examples/axum_host/handlers/handlers
INFO: Build completed successfully, 59 total actions
```

To see a proof fail, change `out.push(byte - 32)` to `out.push(byte - 31)` in `upper` and build again. The code still compiles, but it no longer does what the contract says:

```
ERROR: Checking the theorem of //examples/axum_host/handlers:handlers failed
error: `upper` has goals that its tactic doesn't prove
  --> examples/axum_host/handlers/src/main.rt:41:1
    goal loop-byte-preserved, line 45 : upper.loop-byte { .. }
ERROR: Build did NOT complete successfully
```

The proofs are in [`handlers/proofs`](handlers/proofs). [`Invariants.antt`](handlers/proofs/Invariants.antt) gives each loop its invariant, such as "what is written is the text from `at` on, backwards". [`Lib.antt`](handlers/proofs/Lib.antt) has the lemmas by induction and the answers to the three goals that the default tactic leaves. You don't have to read them to trust the result, since AnTT checks them. Read the contracts and `specs/`.

### What the proofs cover, and what they don't

- **The proofs are about the source.** More exactly, they are about its MIR, the compiler's intermediate representation, and they carry to the x86-64 executable that Bazel links, by [the backend's theorem](../../compiler/backend/refinement/README.md).
- **The WebAssembly module is a tested translation of the same MIR.** [No theorem covers the WebAssembly backend](../WASM.md#source-and-proofs) for a program of this size, and `build-wasm.sh` checks no proof. So prove with Bazel, and then compile. The requests above give the same answers from the proved executable and from the module.
- **WasmEdge confines the module whatever it does.** It reaches the host only through the WASI calls that the server grants, which are three pipes.

## Rattle source in a Rust crate

`handlers/` is a crate of plain Rattle inside this Cargo package. Plain Rattle means `.rt` files, as opposed to the [Rust dialect](../../tests/dialect/README.md) of `.rs` files: nothing checks an overflow or an index as the program runs, and each is a goal to prove instead. A crate keeps its code and contracts in `src/`, the definitions that the contracts use in `specs/`, its proofs in `proofs/`, and a `BUILD.bazel`.

Cargo doesn't know Rattle, and Rattle has no package manager, so the two builds stay apart:

| Tool | What it does with `handlers/` |
|---|---|
| Cargo | Nothing. It compiles `src/main.rs`, which embeds `handlers.wasm` with `include_bytes!` |
| Bazel, with the full Rattle compiler | Checks the proofs, and links an x86-64 executable |
| [`build-wasm.sh`](build-wasm.sh), with the [prebuilt SDK in Docker](../wasmedge/Dockerfile) | Compiles `handlers/src/main.rt` to `handlers.wasm`, in a few seconds and without proofs |

So the Rattle source is kept and versioned with the Rust crate that uses it. The compiled module is a build output, which Git ignores. After a change to a handler:

```sh
bazel build //examples/axum_host/handlers      # from rattle/: prove it
./build-wasm.sh                                # from here: compile it
cargo run --release
```

To try the handlers without the server, run the module as WasmEdge's command line would:

```sh
echo 'Hello' | wasmedge handlers.wasm POST /upper
```

## How a request reaches Rattle

A Rattle program compiles to a WASI command: a module that exports `_start` and `memory`, and nothing else. So a request is one run of the program's `main`, as with CGI.

1. axum takes the request, and refuses a body of more than 64 KiB. Every path but `/` goes to one function, [`rattle`](src/main.rs), which knows no route.
2. [`run`](src/main.rs) makes three pipes and a WASI instance over them with `WasiModule::create_with_fds`. The arguments are `handlers METHOD PATH`, and the body is the standard input.
3. It instantiates the module in a new `Store` and `Vm`, and calls `_start`. In Rattle, `route` picks the handler.
4. The module writes a line with the status, and then the body, which the server sends back as plain text.

Each request gets a fresh instance, with its own linear memory, so no state passes from one request to the next. An instance is given no directory, no environment variable and no socket. The module is read and validated once, when the server starts. A request takes about 1.5 ms on an Apple M-series laptop, in WasmEdge's interpreter.

## Limits

- **Nothing stops a module that doesn't end.** `Vm::run_func_with_timeout` exists on Linux with glibc only, so this example doesn't use it. The four handlers are proved to end, and `route` and `main` are not.
- **The module runs interpreted.** The SDK also has an `aot` feature, which this example doesn't turn on.
- **Eight modules run at once at most**, and each keeps a thread until its `main` returns.
