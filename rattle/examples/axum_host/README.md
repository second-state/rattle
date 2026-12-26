# `axum_host`: verified Rattle handlers in a Rust web server

A web server in Rust, on [axum](https://github.com/tokio-rs/axum), whose request handlers are Rattle functions. axum does the routing, and each route calls one Rattle function by its name. The functions are one WebAssembly module, which [WasmEdge](https://github.com/WasmEdge/WasmEdge) runs inside the server, through the [WasmEdge Rust SDK](https://github.com/WasmEdge/wasmedge-rust-sdk) 0.19.0. It takes two steps, from this folder.

**1. Compile the Rattle handlers to WebAssembly.**

```sh
./build-wasm.sh
```

This writes `handlers.wasm`. The Rattle compiler runs on x86-64 Linux, so [the script](build-wasm.sh) runs it in Docker, which emulates that on other machines. Its last command is the one that matters:

```sh
./wasm.sh examples/axum_host/handlers:handlers examples/axum_host/handlers.wasm \
    --export fibonacci --export upper --export reversed --export count
```

Each `--export` makes a Rattle function one that a host calls by its name. The [prebuilt compiler](../wasmedge/Dockerfile) predates that option, so the script first builds this checkout's compiler with it. This takes a few minutes. The script caches the compiler and libraries in `../../build/axum_host`, separate from local `./wasm.sh setup` builds. Editing a handler only rebuilds the module.

**2. Build the server with Cargo, and run it.** Cargo downloads WasmEdge 0.19.0 as a static library, checks its SHA-256 and links it into the server. It also puts `handlers.wasm` into the executable, so the result is one file that needs no WasmEdge installation.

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

| What you need | Why |
|---|---|
| Docker | The Rattle compiler, in the first step |
| A recent stable Rust | The server |
| macOS on Apple silicon, or Linux on x86-64 or AArch64 | The platforms that the SDK's `bundled` feature has a static WasmEdge for |
| On Linux, `libclang-dev`, `libzstd-dev` and `libfmt-dev` (Debian's names) | The SDK generates its bindings with `bindgen`, and the static library needs the other two |
| Network access on the first build | Cargo's crates and the WasmEdge archive |

## The handlers, and what is proved of each

[`handlers/`](handlers) is a Rattle crate with one handler in each file, and nothing else: no `main`, and no code that reads a request or writes an answer. Each handler has a contract, which says what it returns in terms of a definition in [`specs/Lib.antt`](handlers/specs/Lib.antt).

| Route | Rattle function | Its contract |
|---|---|---|
| `GET /fib/{index}` | [`fibonacci(index: u32) -> Option<u128>`](handlers/src/fib.rt) | A number that it gives is `specs.fib index`, and it gives `None` only if `2 ^ 128 ≤ specs.fib index` |
| `POST /upper` | [`upper(text: &[u8]) -> Vec<u8>`](handlers/src/upper.rt) | `result ≡ specs.upper text.now`: each lower-case ASCII letter as its capital, and every other byte as it is |
| `POST /reverse` | [`reversed(text: &[u8]) -> Vec<u8>`](handlers/src/reverse.rt) | `result ≡ specs.backwards text.now`: the bytes from the last to the first |
| `POST /lines` | [`count(text: &[u8], wanted: u8) -> usize`](handlers/src/lines.rt) | `result ≡ specs.count wanted text.now`: how many of the bytes are the wanted one, here a line's end |

All four are `#[total]`, so the proof also says that they don't panic and that they end. This is all of `upper.rt`, and the definition that its contract names:

```rust
/// The text with its ASCII letters as capitals.
#[total]
pub fn upper(text: &[u8]) -> Vec<u8>
    ensures { result ≡ specs.upper text.now }
{
    let mut out = Vec::new();
    for &byte in text {
        if byte >= b'a' && byte <= b'z' {
            out.push(byte - 32);
        } else {
            out.push(byte);
        }
    }
    out
}
```

```
abbrev pub upper_byte : ℕ → ℕ
upper_byte byte = cond (leb 97 byte && leb byte 122) (byte - 32) byte

abbrev pub upper : List ℕ → List ℕ
upper [] = []
upper (byte ∷ rest) = upper_byte byte ∷ upper rest
```

## How a route calls a Rattle function

All of the server is [`src/main.rs`](src/main.rs), in 120 lines. The routes are axum's:

```rust
let app = Router::new()
    .route("/fib/{index}", get(fib))
    .route("/upper", post(upper))
    .route("/reverse", post(reverse))
    .route("/lines", post(lines));
```

A route makes a fresh instance of the module and calls the function by its name. A number goes in and comes out as it is:

```rust
let returned = instance()?.run_func(None, "fibonacci", params!(index as i32))?;
```

Bytes take two more steps, since the function reads them from the module's own memory. The module's `allocate` makes room there, and the server copies the body in. A Rattle `&[u8]` is then two numbers, the address and the length:

```rust
let (address, length) = put(&mut vm, text)?;
let returned = vm.run_func(None, "upper", params!(address, length))?;
take(&vm, &returned)       // the bytes of the `Vec<u8>` that it returned
```

What comes back is the function's result as Rattle lays it out: a `Vec<u8>` is its address, capacity and length, and an `Option<u128>` is a 1 for `Some` and the number's two halves. [The backend's README](../../compiler/backend/wasm/README.md#exported-functions) has the rule for each type.

The module imports nothing, so the server gives it no WASI, and an instance can reach nothing of the host: no file, no socket, no clock. Each request gets its own instance, with its own memory. A request takes about a millisecond on an Apple M-series laptop, in WasmEdge's interpreter.

### Compared with running each handler as a program

A module from the Rattle compiler used to export only `_start`, which is a program's `main`. An [earlier version of this example](https://github.com/second-state/rattle/tree/3c0ed9830/rattle/examples/axum_host) therefore made each handler a program of its own, which read its argument and the standard input, and wrote its answer to the standard output.

| | With a `main` for each handler | With exported functions |
|---|---|---|
| Rattle beside the four proved functions | Four `main`s of a dozen lines each, proved safe but not correct | A two-line allocator |
| Rattle crates, and modules | 4 and 4 | 1 and 1 |
| The server | 155 lines, with two pipes, two threads and an `unsafe` block for each call | 120 lines, with none of those |
| WASI | Arguments and the three standard streams | None |
| A request | 2 to 3 ms | About 1 ms |

## Checking the proofs

Bazel checks them, with the full Rattle compiler at `build/rattle`, which has to be [bootstrapped](../../README.md#building-from-source) first. A build fails unless every proof checks. From `rattle/` on x86-64 Linux:

```sh
bazel build //examples/axum_host/handlers                  # fails unless every proof checks
bazel run //examples/axum_host/handlers:handlers.dev       # seconds: prints each goal that is still open
```

On another machine, such as a Mac, the same commands run in [the build container](../../tests/wasm/container/run.sh), which Docker emulates:

```sh
tests/wasm/container/run.sh env USER=rattle bazel build //examples/axum_host/handlers
```

The first build also checks the proofs of the standard library, which took 11 minutes in the container on an Apple M-series laptop. After that, a build takes under a minute. One that passes ends with `Build completed successfully`, and prints nothing about the proofs.

To see a proof fail, change `out.push(byte - 32)` to `out.push(byte - 31)` in `upper` and build again. The code still compiles, but it no longer does what the contract says:

```
ERROR: Checking the theorem of //examples/axum_host/handlers:handlers failed
error: `upper-upper` has goals that its tactic doesn't prove
    goal loop-byte-preserved, line 11 : upper-upper.loop-byte { .. }
ERROR: Build did NOT complete successfully
```

The proofs are in [`handlers/proofs/`](handlers/proofs). `Invariants.antt` gives each loop its invariant, such as "what is written is the text from `at` on, backwards" for `reversed`. `Lib.antt` has the lemmas by induction and the answers to the three goals that the default tactic leaves. A name there starts with the function's file, as in `upper-upper`. You don't have to read them to trust the result, since AnTT checks them. Read the contracts and `specs/`.

### What the proofs cover, and what they don't

- **The proofs are about the source.** More exactly, they are about its MIR, the compiler's intermediate representation.
- **The WebAssembly module is a tested translation of the same MIR.** [No theorem covers the WebAssembly backend](../WASM.md#source-and-proofs) for a program of this size, and `build-wasm.sh` checks no proof. So prove with Bazel, and then compile.
- **The call from Rust is not proved either.** The server has to pass each function what its signature says, and to read the result as Rattle lays it out. These four functions require nothing more of their caller.
- **WasmEdge confines the module whatever it does.** It imports nothing, so it can only compute.

## Rattle source in a Rust crate

`handlers/` is a crate of plain Rattle inside this Cargo package. Plain Rattle means `.rt` files, as opposed to the [Rust dialect](../../tests/dialect/README.md) of `.rs` files: nothing checks an overflow or an index as the program runs, and each is a goal to prove instead.

```
handlers/
  BUILD.bazel            rattle_library(name = "handlers", deps = ["//library/std"])
  src/lib.rt             the list of the files, and the allocator
  src/fib.rt             fibonacci
  src/upper.rt           upper
  src/reverse.rt         reversed
  src/lines.rt           count
  specs/Lib.antt         what the contracts mean
  proofs/                the loops' invariants, and answers to goals
```

Cargo doesn't know Rattle, and Rattle has no package manager, so the two builds stay apart:

| Tool | What it does with `handlers/` |
|---|---|
| Cargo | Nothing. It compiles `src/main.rs`, which embeds `handlers.wasm` with `include_bytes!` |
| Bazel, with the full Rattle compiler | Checks the proofs |
| [`build-wasm.sh`](build-wasm.sh) | Compiles the crate to `handlers.wasm`, in a few seconds and without proofs |

To add a handler, add a file to `handlers/src/` and its name to `lib.rt`, an `--export` to `build-wasm.sh`, and a route to `src/main.rs`. To try one without the server, call it from WasmEdge's command line:

```sh
wasmedge --reactor handlers.wasm fibonacci 10      # prints 1, 0, 55 and 0: `Some(55)`
```

## What a real server would add

The host is kept short, to show the path of a request. It leaves these out:

- **Running a call off the threads that serve connections**, as with `tokio::task::spawn_blocking`. Here a call holds one until the function returns.
- **A limit on how long a call runs**, for functions that aren't proved to end. `Vm::run_func_with_timeout` exists on Linux with glibc only.
- **A limit on the size of a body.** axum's default is 2 MB.
- **Reading and validating the module once**, when the server starts. Here every request does it again.
- **Compiling the module ahead of time.** It runs interpreted. The SDK has an `aot` feature, which this example doesn't turn on.
