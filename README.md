# Rattle for WebAssembly

This repository is the home of the WebAssembly compiler target for the [Rattle](https://github.com/anthropics/rattle) language. It is a fork of Rattle that adds a backend from Rattle's MIR to WebAssembly, a runtime on WASI, and examples and tests that run on [WasmEdge](https://github.com/WasmEdge/WasmEdge). The rest of Rattle is here as it was released: the language and its x86-64 Linux compiler, the AnTT proof assistant and the x86 model.

Research preview. Not maintained and not accepting contributions.

> [!WARNING]
> Rattle is not security audited, so it should not be used for deployment or verification of untrusted or malicious code. The WebAssembly backend and its runtime are tested, not proved. See [what is verified](#what-is-verified).

| For WebAssembly | Contents |
|---|---|
| [`rattle/compiler/backend/wasm`](rattle/compiler/backend/wasm/README.md) | The backend: a whole program's MIR to one module, with its limits and tests |
| [`rattle/compiler/backend/wasm/refinement`](rattle/compiler/backend/wasm/refinement/README.md) | AnTT certificates that tie a module's exact bytes to MIR, so far for three small kinds of program |
| `rattle/library/wasi` | The runtime: Linux's system calls answered with WASI's, and with WasmEdge's sockets |
| [`rattle/wasm.sh`](rattle/wasm.sh) | The driver that compiles a source file or a Bazel label to a module |
| [`rattle/examples/WASM.md`](rattle/examples/WASM.md) | The examples, and what is proved of each |
| `rattle/tests/wasm` | The tests on WasmEdge, the build container and the SDK's packaging |

## Run the WebAssembly examples

A Rattle program compiles to one WebAssembly module for WASI preview 1, which runs wherever WasmEdge does. The Rattle compiler itself runs on x86-64 Linux with AVX2, so on other machines, such as a Mac with Apple silicon, it runs in Docker. Run the commands below from the root of a checkout.

### 1. Install WasmEdge

The examples are tested on [WasmEdge 0.19.0](https://github.com/WasmEdge/WasmEdge/releases/tag/0.19.0).

```sh
curl -sSf https://raw.githubusercontent.com/WasmEdge/WasmEdge/master/utils/install.sh | bash -s -- -v 0.19.0
source $HOME/.wasmedge/env
wasmedge --version         # wasmedge version 0.19.0
```

### 2. Compile a Rattle program in Docker

[The image](rattle/examples/wasmedge/Dockerfile) holds the [prebuilt Rattle SDK](rattle/examples/WASM.md#compile-with-the-prebuilt-sdk) and WasmEdge, and checks the SHA-256 of both. Build it once, and then compile a program in a couple of seconds. Bootstrapping the Rattle compiler, which takes hours, isn't needed.

```sh
docker build --platform linux/amd64 -t rattle-wasm-sdk rattle/examples/wasmedge
rattlec() { docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" -v "$PWD:/src" rattle-wasm-sdk "$@"; }

rattlec rattle/tests/programs/hello/src/main.rt hello.wasm
wasmedge hello.wasm        # hello
```

`rattlec SOURCE OUTPUT` takes any program in one file that needs only the standard library, in plain Rattle (`.rt`) or in the [Rust dialect](rattle/tests/dialect/README.md) (`.rs`). Paths count from the folder that you run it in. **The SDK skips proofs**, so it compiles a program whether or not its contracts hold.

### 3. Validate a Rattle program in Docker

There are three checks, and each says something different.

**That a module is valid WebAssembly.** This takes a moment, and says that the module is well formed. It says nothing of what the program does.

```sh
docker run --rm --platform linux/amd64 -v "$PWD:/src" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 hello.wasm
```

**That a module's exact bytes do what its MIR does.** AnTT checks [a certificate](rattle/compiler/backend/wasm/refinement/README.md) for each module. So far the compiler writes one for three small kinds of program: a `main` that returns a constant, one that writes up to 64 literal bytes to stdout, and [a loop that retries short writes](rattle/examples/WASM.md#retry-short-writes). This needs a source checkout, [the build container](rattle/tests/wasm/container/run.sh), and AnTT, which Cargo builds. The prebuilt SDK is the compiler that rebuilds the backend from the checkout. On an Apple M-series laptop the setup takes about ten minutes, and then a check takes about ten seconds.

```sh
cd rattle
tests/wasm/container/run.sh bash -ec '
  (cd ../antt && cargo build --locked --release -p antt --target-dir ../rattle/build/cargo \
    --config profile.release.lto=false --config profile.release.codegen-units=16 --config profile.release.opt-level=1)
  mkdir -p build/seed
  curl -fsSL https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasm-linux-x86_64.tar.gz -o build/seed/sdk.tar.gz
  echo "3f2a1dc8202ad69534a1979b0936d362f6f5dd7fb21a24c52bb276882829819d  build/seed/sdk.tar.gz" | sha256sum -c -
  tar -xzf build/seed/sdk.tar.gz -C build/seed --strip-components 1
  cp -R build/seed/build/compiler build/
  ./wasm.sh setup build/seed/build/wasm/compiler/wasm_compiler'

tests/wasm/container/run.sh ./wasm.sh verify-mir examples/verified_hello.rt build/verified_hello.wasm
tests/wasm/container/run.sh ./wasm.sh recheck-mir examples/verified_hello.rt build/verified_hello.wasm
wasmedge build/verified_hello.wasm        # Hello, World!
cd ..
```

`verify-mir` writes the module, and `build/verified_hello.wasm.proof.json` beside it, only after AnTT accepts the proof. The module has 206 bytes, since the compiler writes these kinds of program in a way of their own. It refuses any other program, such as the calculator, with `unsupported MIR for a WebAssembly certificate`.

**That a program's source meets its contracts.** This is Rattle's own verification, which Bazel runs with the full compiler: `bazel build` fails unless every proof checks. The full compiler has to be [bootstrapped](rattle/README.md#building-from-source) first, which takes four to six hours on a 12-core x86-64 machine with 32 GiB of memory, and longer under emulation.

```sh
cd rattle
tests/wasm/container/run.sh ./bootstrap.sh                          # once, for hours
tests/wasm/container/run.sh env USER=rattle bazel build //examples/wasi_calc     # fails unless every proof checks
tests/wasm/container/run.sh env USER=rattle bazel run //examples/wasi_calc:wasi_calc.dev    # seconds: the goals still open
cd ..
```

### 4. The Rattle calculator

[`wasi_calc`](rattle/examples/wasi_calc/README.md) is a command-line calculator in plain Rattle. Its proofs say that no integer overflows, that no index is out of bounds, and that `fibonacci` gives the Fibonacci number of its specification.

```sh
rattlec examples/wasi_calc:wasi_calc /src/wasi_calc.wasm
wasmedge wasi_calc.wasm eval "2 * (3 + 4) ^ 2 - 10 / 4"    # 95.5
wasmedge wasi_calc.wasm primes 30
wasmedge wasi_calc.wasm fib 186                            # the last that fits in 128 bits
wasmedge wasi_calc.wasm fib 187                            # fib(187) doesn't fit in 128 bits
```

A label such as `examples/wasi_calc:wasi_calc` names a program whose sources are in the SDK, so the output's path starts with `/src`.

### 5. The Rattle web server

[`wasi_http`](rattle/examples/wasi_http/src/main.rs) is an HTTP server in one file, on `std::net::TcpListener`, that also serves a page whose form calls it. It listens on all interfaces without TLS, so run it on a trusted network.

```sh
rattlec examples/wasi_http:wasi_http /src/wasi_http.wasm
wasmedge wasi_http.wasm 18080
```

Open [http://127.0.0.1:18080/](http://127.0.0.1:18080/), enter `Hello WasmEdge` and click **Upper case**. The browser shows `HELLO WASMEDGE` and the terminal logs `POST /upper`. From another terminal, `curl -d 'Hello WasmEdge' http://127.0.0.1:18080/upper` sends the same request. Press Ctrl+C to stop the server.

<img src="rattle/examples/wasmedge/wasmedge-http.gif" width="800" alt="The Rattle HTTP server handles Upper case, Reverse, Count and Echo requests from the browser. The terminal shows each POST.">

The [notes app](rattle/examples/WASM.md#a-notes-app-with-a-json-api) is a larger server, on [a web framework in the style of Axum](rattle/examples/web/README.md) that is written in Rattle.

### 6. Verified Rattle handlers in a Rust web server

[`axum_host`](rattle/examples/axum_host/README.md) is a web server in Rust, on [axum](https://github.com/tokio-rs/axum), whose request handlers are Rattle functions. axum does the routing, and each route calls one Rattle function by its name. The first step compiles the Rattle crate to one WebAssembly module, which exports each handler. The second has Cargo link WasmEdge into the server with the [WasmEdge Rust SDK](https://github.com/WasmEdge/wasmedge-rust-sdk) 0.19.0, embed the module, and run it.

```sh
cd rattle/examples/axum_host
./build-wasm.sh                                             # Rattle to WebAssembly, in Docker
cargo run --release                                         # the server, with WasmEdge and the module in it

curl http://127.0.0.1:3000/fib/186                          # from another terminal
curl -d 'Hello, WasmEdge' http://127.0.0.1:3000/upper
```

The handlers are a [crate of plain Rattle](rattle/examples/axum_host/README.md#rattle-source-in-a-rust-crate) inside the Cargo package, with no `main`: the compiler's [`--export`](rattle/compiler/backend/wasm/README.md#exported-functions) lets the server call each function directly. Each one has a contract, such as `result ≡ specs.upper text.now`, and [Bazel builds the crate only if every contract is proved](rattle/examples/axum_host/README.md#checking-the-proofs). The prebuilt compiler is older than `--export`, so the script builds this checkout's compiler first, in about three minutes.

### The five demos without Docker

Steps 4 and 5 also work with no compiler at all. [Download the five prebuilt demos](https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasmedge-demo.zip), which include the calculator and both servers, and run them with WasmEdge alone.

```sh
unzip rattle-wasmedge-demo.zip
cd rattle-wasmedge-demo
wasmedge wasi_http.wasm 18080
```

[Watch all five demos](rattle/examples/WASM.md#watch-all-five-demos) · [Download the 88-second video](https://github.com/second-state/rattle/releases/download/wasmedge-demo-v1/rattle-wasmedge-demos.mp4) · [All the examples](rattle/examples/WASM.md)

## What is verified

A Rattle program can be verified: its contracts are proved of its MIR, the compiler's intermediate representation, and AnTT checks the proofs. How far that reaches depends on the target.

| | x86-64 Linux | WebAssembly |
|---|---|---|
| The program meets its contracts, with no undefined behavior | Proved of its MIR, when Bazel builds it | The same proofs, of the same MIR. `wasm.sh` and the SDK don't check them, so check them with Bazel |
| The compiled code does what the MIR does | Proved: [the backend's theorem](rattle/compiler/backend/refinement/README.md) carries the guarantees to the executable's bytes, for a program without foreign code | Tested. A [certificate](rattle/compiler/backend/wasm/refinement/README.md) proves it only for three small kinds of program |
| The runtime under the program | The standard library's proofs are checked too, down to a model of Linux's system calls | `library/wasi` is tested: no proof covers it |
| The machine | A formal model of x86 and Linux, which is tested against real ones | WasmEdge is trusted, and there is no model of it |

So a verified x86-64 executable is correct with respect to its contracts, given [the trusted base](rattle/docs/THREAT_MODEL.md#what-is-trusted). A WebAssembly module is a tested translation of a program whose source can be proved. Don't call it verified, apart from the three certified kinds.

Three more limits apply to both targets:

- **The front end is trusted.** Proofs are about MIR, and the lowering of source to MIR has [known bugs](rattle/docs/THREAT_MODEL.md#known-bugs-in-the-front-end). A proof describes the MIR that the front end produced.
- **A proof says what the contract says, and no more.** The calculator's proofs say nothing of whether its parser ends, or whether its sieve gives the primes.
- **Plain Rattle has no checks at run time.** An overflow or a bad index is a proof obligation, so a `.rt` program that is compiled without its proofs can corrupt its memory. Programs in the Rust dialect abort instead.

## Overview

Rattle functions are annotated with `requires` and `ensures` contracts, which are expressed in AnTT. For example, this accessor of [a `Vec`](rattle/tests/programs/vec/vec/src/lib.rt) has no bounds check, since each caller proves that the index is in bounds.

```rattle
#[total]
pub fn at(&self, index: usize) -> &T
    requires { index < length self.now }
    ensures { specs.IsAt self.now index result.now }
{
    unsafe { &*self.buffer.as_ptr().add(index) }
}
```

Rattle has fully defined formal semantics on its MIR, the compiler's intermediate representation, and a function's contracts are lifted into proof obligations over its MIR. The compiler then lowers MIR into an x86 Linux executable via its verified backends, and each backend has to prove that it preserves the original program's semantics. Because the surface language does not currently have defined semantics, the frontend's compilation of Rattle source to MIR is trusted. 

The compiler itself is [bootstrapped directly from AnTT](rattle/README.md#bootstrapping). See [the threat model](rattle/docs/THREAT_MODEL.md) for more details.

## Demos

### Rattle

- [A verified compiler](rattle/examples/exprc/README.md) from a small expression language to x86 executables. Its specification is just an interpreter, and its theorem is one line: when Linux loads and runs the bytes it emits, they print what the interpreter returns.
- [A verified zlib](rattle/examples/zlib/README.md) that decompresses whole files about 1.5x as fast as libdeflate, the fastest unverified library in our preliminary benchmark. Three implementations meet the same 500-line specification, and even the inline AVX-512 assembly is proved.
- [A verified ray tracer](rattle/examples/ray_tracer/README.md), proved from the physics over real numbers down to floating point, SIMD and threads. Its specification is proven to converge to the rendering equation, and the implementation is competitive with industry ray tracers on millions of shapes (preliminary).

### AnTT

- [Nearly all of Lean's Mathlib](antt/mathlib/README.md), as an AnTT library: over 230,000 theorems, translated and checked.
- [An existing Lean proof of the Generalized Riemann Hypothesis](antt/mathlib/README.md), based on Levent Alpöge's proof with Claude, and translated into 1.4 GB of AnTT proof terms and checked. The same checker that verifies your Rattle programs scales to research mathematics. Note that this proof has not been peer-reviewed yet.

### The formal x86 processor model

- [Linux boots on the model](x86-model/x86-examples/README.md), from reset to a shell on four processors. It can also boot a second Linux inside a virtual machine. The model is executable (in Lean) and complete enough to run a real kernel.
- [Full user-space applications](x86-model/x86-examples/README.md), such as GCC, Python, Java with its JIT, nginx and Doom run. Even Lean runs on the model, where it checks a proof about the model while running on the model.
- [A verified compiler for a small expression language in Lean](x86-model/x86-demo/README.md), the counterpart of the Rattle one, shows how to prove programs against the model.

## Getting Started

- To write Rattle programs, [build the compiler](rattle/README.md#building-from-source) and read [the guide](rattle/docs/GUIDE.md).
- To learn AnTT, read [the primer](antt/docs/primer.md).
- To work with an AI model, give it [the two skills](skills). They follow the Agent Skills format, so you can copy them into your tool's folder of skills.
- To run binaries on the x86 processor model, follow [its build instructions](x86-model/README.md#building) and look at [the demo applications](x86-model/x86-examples/README.md).

## Security considerations

[The threat model](rattle/docs/THREAT_MODEL.md) enumerates the trusted base, and lists known holes. [AnTT's README](antt/README.md#trusted-base) describes the proof checker's trusted base.

- AnTT and Rattle both have known holes, and there may be more. Please do not use either for production use cases.
- Bootstrapping the Rattle toolchain depends on AnTT, which is currently unverified, which then uses the Rust toolchain. Theorems about Rattle's compiler do not strictly carry over to the `rattle` executable since it statically links AnTT and musl.
- Our proofs end at a model of x86 and Linux, whose match with the real ones is tested, not proved. It makes assumptions about its environment, and nothing checks them at run time. For example, it assumes the processor and kernel have no bugs, no debugger is attached, and nobody (including the program itself) writes to its memory through `/proc`. See [the threat model summary](rattle/docs/THREAT_MODEL.md#the-machine) and the full lists of assumptions for [Linux](x86-model/x86-user/docs/CLAIM.md) and [the processor](x86-model/x86/docs/CLAIM.md).
- A check does not defend against hostile build files or forged caches. Do not share AnTT's or Bazel's cache with people or jobs that you do not trust.
- Rattle makes no guarantees for a program that's built without proofs.
- The scripts under `tools` and `tests` folders are for trusted input only.

## Open questions

- **Effects**: Contracts can say which system calls a function makes and whether it may panic or fail to terminate, but each statement has its own mechanism. Can we unify these with an effect system in the surface language?
- **Contract legibility**: How can we make contracts legible to human readers that aren't familiar with AnTT? And how can we design the "pit of success" for adopting formal methods?
- **Proving abort-freedom with stack and heap overflows**: Rattle's semantics model stack and heap overflows but currently don't provide a mechanism to rule them out. How should resource bounds look in contracts and get passed to the optimizing backend?
- **Proving liveness and constant time**: We can prove termination but can't show liveness or security properties around timing or side channels.
- **Proving FFI**: Calls to C take their declared contract as an axiom, and no theorem covers the resulting executable. Is there a way we can easily compose theorems across languages?
- **Rattle for kernel development**: Rattle is ideal for high assurance kernel development but needs a freestanding target, model of the hardware, and assembly stubs that don't conform to the calling convention.
- **More targets**: How should library crates be proven across multiple target architectures and operating systems? We currently only support x86-64 Linux with no glibc.
- **Scaling verification**: Rattle currently verifies a single userspace Linux process. How can it scale up to theorems for large distributed systems?
- **Incremental adoption**: How can we make it easy to incrementally adopt Rattle within an existing Rust crate graph as well as from other language ecosystems, like JavaScript, the JVM, and .NET?
- **Toolchain and package management**: Rattle currently assumes a monorepo-like setup driven by Bazel and doesn't provide any package registry.

## Acknowledgments

Rattle builds on decades of work from the programming languages community. We owe the most to:

- **Rust**: Rattle's syntax, type system, MIR, and standard library all follow Rust's, and our borrow checker follows Polonius. Our design for pinning comes from withoutboats's articles, especially Pinned Places (withoutboats, 2024).
- **RustBelt and its successors**: Our program logic builds on Iris (Jung et al., JFP 2018), RustBelt (Jung et al., POPL 2018), RustBelt Meets Relaxed Memory (Dang et al., POPL 2020), RustHornBelt (Matsushita et al., PLDI 2022), RefinedRust (Gäher et al., PLDI 2024) and its follow-up (Gäher et al., OOPSLA 2026), and Nola (Matsushita et al., PLDI 2025).
- **Semantics**: MIR's semantics draw on MiniRust, Miri (Jung et al., POPL 2026), Interaction Trees (Xia et al., POPL 2020), Choice Trees (Chappe et al., POPL 2023), and VIP (Lepigre et al., POPL 2022).
- **Termination and deadlock freedom**: We follow Deadlock-Free Channels and Locks (Leino et al., ESOP 2010), Modular Termination Verification (Jacobs et al., ECOOP 2015), and Ghost Signals (Reinhard et al., CAV 2021).
- **Verified compilation**: Our backend's proofs follow the papers on CompCert (Leroy, CACM 2009) and Concurrent CompCert (Cuellar et al., Princeton TR 2020), along with Sequential Reasoning for Optimizing Compilers under Weak Memory Concurrency (Cho et al., PLDI 2022).
- **Compilers and runtimes**: We take our approach to generics from Swift, many optimizations from LLVM, our compiler's data-oriented design from Zig, and our allocator's design from Mimalloc (Leijen et al., APLAS 2019).
- **Type theory**: AnTT implements Cartesian cubical type theory (Angiuli et al., MSCS 2021) with higher inductive types (Cavallo et al., POPL 2019). It draws on cooltt, redtt, Agda, and András Kovács's cctt and smalltt, and its libraries follow Lean and Mathlib.
- **Processor and memory modeling**: We implement a standard non-deterministic operational semantics that describe x86 processors. The instruction semantics are based on the Intel and AMD manuals, as well as on synthesis of observed experimental data, similar to Stratified Synthesis (Heule et al., PLDI 2016). We implement an x86-TSO memory model (Sewell et al., CACM 2010).

See [Rattle's related work](rattle/RELATED_WORK.md), [AnTT's sources](antt/docs/sources.md), and [the notices](NOTICE) for the full lists.

## License

Copyright 2026 Anthropic PBC

The code is under the [Apache License 2.0](LICENSE), except where a folder's `NOTICE` or license file says otherwise. [`NOTICE`](NOTICE) lists the notices for the work of others.
