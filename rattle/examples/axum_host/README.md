# `axum_host`: verified Rattle handlers in a Rust web server

A web server in Rust, on [axum](https://github.com/tokio-rs/axum), whose request handlers are Rattle functions. axum does the routing, and each route calls one Rattle function, which is a program of its own in one file and a WebAssembly module of its own. [WasmEdge](https://github.com/WasmEdge/WasmEdge) is linked into the server with the [WasmEdge Rust SDK](https://github.com/WasmEdge/wasmedge-rust-sdk) 0.19.0, and so are the modules. It takes two steps, from this folder.

**1. Compile the Rattle handlers to WebAssembly.** The Rattle compiler runs on x86-64 Linux, so it runs in Docker, which emulates that on other machines. The first command builds [an image](../wasmedge/Dockerfile) with the prebuilt Rattle compiler, once. The loop compiles each handler's file to a module, in a few seconds.

```sh
docker build --platform linux/amd64 -t rattle-wasm-sdk ../wasmedge
for name in fib upper reverse lines; do
  docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" -v "$PWD:/src" \
      rattle-wasm-sdk handlers/$name/src/main.rt $name.wasm
done
```

[`./build-wasm.sh`](build-wasm.sh) runs these commands, and checks that each module is valid.

**2. Build the server with Cargo, and run it.** Cargo downloads WasmEdge 0.19.0 as a static library, checks its SHA-256 and links it into the server. It also puts the four modules of the first step into the executable, so the result is one file that needs no WasmEdge installation.

```sh
cargo run --release
```

If the first step hasn't run, this stops with `couldn't read src/../fib.wasm`. Open [http://127.0.0.1:3000/](http://127.0.0.1:3000/) for a page that calls each handler, or use `curl`:

```sh
curl http://127.0.0.1:3000/fib/186                               # fib(186) = 332825110087067562321196029789634457848
curl http://127.0.0.1:3000/fib/187                               # 400: fib(187) doesn't fit in 128 bits
curl -d 'Hello, WasmEdge' http://127.0.0.1:3000/upper            # HELLO, WASMEDGE
curl -d 'Hello, WasmEdge' http://127.0.0.1:3000/reverse          # egdEmsaW ,olleH
curl --data-binary $'one\ntwo\n' http://127.0.0.1:3000/lines     # 2
```

The first step compiles the handlers without checking their proofs. [Checking the proofs](#checking-the-proofs) is a separate step, with Bazel.

The server listens on `127.0.0.1:3000`, over plain HTTP.

| What you need | Why |
|---|---|
| Docker | The Rattle compiler, in the first step |
| Rust 1.87 or later | `std::io::pipe` |
| macOS on Apple silicon, or Linux on x86-64 or AArch64 | The platforms that the SDK's `bundled` feature has a static WasmEdge for |
| On Linux, `libclang-dev`, `libzstd-dev` and `libfmt-dev` (Debian's names) | The SDK generates its bindings with `bindgen`, and the static library needs the other two |
| Network access on the first build | Cargo's crates and the WasmEdge archive |

## The routes, and what is proved of each handler

The routes are in [`src/main.rs`](src/main.rs), as with any axum server:

```rust
let app = Router::new()
    .route("/fib/{index}", get(fib))
    .route("/upper", post(upper))
    .route("/reverse", post(reverse))
    .route("/lines", post(lines))
```

Each of those four Rust functions runs one module and sends back what it wrote. The work is in Rattle. Each handler has a contract, which says what it returns in terms of a definition in its `specs/Lib.antt`.

| Route | Rattle file and module | Rattle function | Its contract |
|---|---|---|---|
| `GET /fib/{index}` | [`handlers/fib/src/main.rt`](handlers/fib/src/main.rt), `fib.wasm` | `fibonacci(index: u32) -> Option<u128>` | A number that it gives is `specs.fib index`, and it gives `None` only if `2 ^ 128 ≤ specs.fib index` |
| `POST /upper` | [`handlers/upper/src/main.rt`](handlers/upper/src/main.rt), `upper.wasm` | `upper(text: &[u8]) -> Vec<u8>` | `result ≡ specs.upper text.now`: each lower-case ASCII letter as its capital, and every other byte as it is |
| `POST /reverse` | [`handlers/reverse/src/main.rt`](handlers/reverse/src/main.rt), `reverse.wasm` | `reversed(text: &[u8]) -> Vec<u8>` | `result ≡ specs.backwards text.now`: the bytes from the last to the first |
| `POST /lines` | [`handlers/lines/src/main.rt`](handlers/lines/src/main.rt), `lines.wasm` | `count(text: &[u8], wanted: u8) -> usize` | `result ≡ specs.count wanted text.now`: how many of the bytes are the wanted one, here a line's end |

All four are `#[total]`, so the proof also says that they don't panic and that they end. Each file also has a `main` of about ten lines, which reads the argument or the body, calls the function and writes what it returns. For `main` the proof says that it has no undefined behavior, and so no overflow and no index out of bounds. It makes no claim about what `main` reads and writes, so that is tested.

### Why each handler has a `main`

A WebAssembly module from the Rattle compiler exports `_start`, which is the program's `main`, and `memory`. It exports no other function, so a host can't call `upper` by name. With one program for each handler, a module's only entry is its handler. An argument reaches it as a command-line argument, and a body as the standard input.

Calling several functions of one module by name, with typed parameters, would take a compiler that exports functions and that defines how a slice and a `Vec` cross the boundary. The backend doesn't have that yet.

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
bazel build //examples/axum_host/handlers/...             # all four: fails unless every proof checks
bazel run //examples/axum_host/handlers/upper:upper.dev    # seconds: prints each goal of one that is still open
```

The Rattle compiler runs on x86-64 Linux only, so on another machine, such as a Mac, the same commands run in [the build container](../../tests/wasm/container/run.sh), which Docker emulates:

```sh
tests/wasm/container/run.sh env USER=rattle bazel build //examples/axum_host/handlers/...
```

The first build also checks the proofs of the standard library, which took 11 minutes in the container on an Apple M-series laptop. After that, a build of the four crates takes under a minute. A build that passes ends like this, and prints nothing about the proofs:

```
INFO: Build completed successfully, 8 total actions
```

To see a proof fail, change `out.push(byte - 32)` to `out.push(byte - 31)` in `upper` and build again. The code still compiles, but it no longer does what the contract says:

```
ERROR: Checking the theorem of //examples/axum_host/handlers/upper:upper failed
error: `upper` has goals that its tactic doesn't prove
  --> examples/axum_host/handlers/upper/src/main.rt:19:1
    goal loop-byte-preserved, line 23 : upper.loop-byte { .. }
ERROR: Build did NOT complete successfully
```

The proofs are in each crate's `proofs/`. `Invariants.antt` gives each loop its invariant, such as "what is written is the text from `at` on, backwards" in [`reverse`](handlers/reverse/proofs/Invariants.antt). `Lib.antt` has the lemmas by induction and the answer to a goal that the default tactic leaves, of which `fib`, `reverse` and `lines` have one each. You don't have to read them to trust the result, since AnTT checks them. Read the contracts and `specs/`.

### What the proofs cover, and what they don't

- **The proofs are about the source.** More exactly, they are about its MIR, the compiler's intermediate representation, and they carry to the x86-64 executable that Bazel links, by [the backend's theorem](../../compiler/backend/refinement/README.md).
- **Each WebAssembly module is a tested translation of the same MIR.** [No theorem covers the WebAssembly backend](../WASM.md#source-and-proofs) for a program of this size, and `build-wasm.sh` checks no proof. So prove with Bazel, and then compile. The requests above give the same answers from the proved executables and from the modules.
- **WasmEdge confines a module whatever it does.** It reaches the host only through what the server grants: two pipes, and its own standard error.

## Rattle source in a Rust crate

Each folder of `handlers/` is a crate of plain Rattle inside this Cargo package. Plain Rattle means `.rt` files, as opposed to the [Rust dialect](../../tests/dialect/README.md) of `.rs` files: nothing checks an overflow or an index as the program runs, and each is a goal to prove instead. A crate keeps its code and contracts in `src/`, the definitions that the contracts use in `specs/`, its proofs in `proofs/`, and a `BUILD.bazel`.

```
handlers/upper/
  BUILD.bazel            rattle_binary(name = "upper", deps = ["//library/std"])
  src/main.rt            the handler, its contract and its main
  specs/Lib.antt         what the contract means
  proofs/Invariants.antt the loop's invariant
  proofs/Lib.antt        the default tactic, and answers to goals
```

Cargo doesn't know Rattle, and Rattle has no package manager, so the two builds stay apart:

| Tool | What it does with `handlers/` |
|---|---|
| Cargo | Nothing. It compiles `src/main.rs`, which embeds each module with `include_bytes!` |
| Bazel, with the full Rattle compiler | Checks the proofs, and links an x86-64 executable for each handler |
| [`build-wasm.sh`](build-wasm.sh), with the [prebuilt SDK in Docker](../wasmedge/Dockerfile) | Compiles each `handlers/NAME/src/main.rt` to `NAME.wasm`, in a few seconds and without proofs |

So the Rattle source is kept and versioned with the Rust crate that uses it. The compiled modules are build outputs, which Git ignores. After a change to a handler:

```sh
bazel build //examples/axum_host/handlers/...  # from rattle/: prove it
./build-wasm.sh                                # from here: compile it
cargo run --release
```

To add a handler, add a folder to `handlers/` and its name to `build-wasm.sh`, and give it a route in `src/main.rs`. To try one without the server, run its module as WasmEdge's command line would:

```sh
echo 'Hello' | wasmedge upper.wasm
wasmedge fib.wasm 186
```

## How a request reaches Rattle

[`src/main.rs`](src/main.rs) has about 150 lines, and one function, `run`, does all the work with WasmEdge.

1. axum matches the route. It answers 404 and 405 itself, and refuses an index of `/fib` that is no `u32`.
2. The route's function calls `run` with its module. `run` makes two pipes and a WASI instance over them with `WasiModule::create_with_fds`. The index is an argument, and a body is the standard input.
3. It loads the module into a new `Store` and `Vm`, and calls `_start`, which is the handler's `main`.
4. What the module wrote to its standard output is the function's result, which the server sends back. For `fibonacci`, a status of 1 means that it returned `None`.

Each request gets a fresh instance, with its own linear memory, so no state passes from one request to the next. An instance is given no directory, no environment variable and no socket. A request takes 2 to 3 ms on an Apple M-series laptop, in WasmEdge's interpreter.

## What a real server would add

The host is kept short, to show the path of a request. It leaves these out:

- **A limit on how long a module runs.** A module that doesn't end keeps a thread. `Vm::run_func_with_timeout` exists on Linux with glibc only. The four handlers are proved to end, and their `main`s are not.
- **A limit on how many modules run at once**, such as a semaphore around `call`.
- **Reading and validating each module once**, when the server starts. Here every request does it again.
- **Compiling the modules ahead of time.** They run interpreted. The SDK has an `aot` feature, which this example doesn't turn on.
