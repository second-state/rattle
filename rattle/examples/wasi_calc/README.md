# `wasi_calc`: a proved calculator

A command-line calculator in plain Rattle (`src/main.rt`). Bazel builds it only if its proofs check, and the same source compiles to a WebAssembly module for WasmEdge.

```sh
calc eval "2 * (3 + 4) ^ 2 - 10 / 4"    # 95.5
calc fib 186                             # 332825110087067562321196029789634457848
calc primes 50
calc stats 3 1.5 8 4.25 10
```

## What is proved

In plain Rattle nothing checks an overflow or an index as the program runs. Each is a goal, and the build fails until every goal has a proof.

| Function | What the build proves |
|---|---|
| Every function | No integer overflows, and no index is out of bounds. |
| `fibonacci` | It ends, and it gives the Fibonacci number of [`specs/Lib.antt`](specs/Lib.antt). It gives `None` only for a number that doesn't fit in 128 bits. |
| `Parser::peek` | A byte that it gives is inside the text, which is what lets the parser step past it. |
| `primes_below` | The sieve has a place for every number that it marks. |

What isn't proved: that the parser ends, that `primes_below` gives the primes, and anything about the floats, which are `MaybeNan<f64>` since `1e308 * 10 - 1e308 * 10` has no value. `main` and `run` print, so they promise nothing but safety.

The contract of `fibonacci` reads:

```rattle
#[total]
fn fibonacci(index: u32) -> Option<u128>
    ensures fits { (number : ℕ) → result ≡ Some number → number ≡ specs.fib index }
    ensures too_large { result ≡ None → 2 ^ 128 ≤ specs.fib index }
```

The proof is in two files. [`proofs/Invariants.antt`](proofs/Invariants.antt) gives each loop its invariant, such as "`last` is the number at `step`, and `before` is the one before it". [`proofs/Lib.antt`](proofs/Lib.antt) has three lemmas about `fib` by induction, and the answer to the one goal that the default tactic leaves.

### The proof found a bug

The first version computed one number more than it returned:

```rattle
for _ in 0..index {
    let next = before.checked_add(last)?;   // the number at index + 1, on the last turn
    before = last;
    last = next;
}
Some(before)
```

With the same contract, the prover refused the clause `too_large`:

```
error: `fibonacci` has goals that its tactic doesn't prove
    goal returns-in_err-next-clause-too_large, line 145 : ⟦result ≡ None → 2 ^ 128 ≤ specs.fib index⟧
```

The clause is false there: `fib(186)` fits in 128 bits, and that version gave `None` for it, since `fib(187)` doesn't. The tests had not caught it.

## Checking the proofs

Bazel takes the compiler from `build/rattle`, as [the repository's README](../../README.md#building-from-source) says.

```sh
bazel run //examples/wasi_calc:wasi_calc.dev    # seconds: prints each goal that is still open
bazel build //examples/wasi_calc                # checks every proof, and links the executable
python3 examples/wasi_calc/tests/e2e.py bazel-bin/examples/wasi_calc/wasi_calc --runner ""
```

To see a proof fail, change `Some(last)` to `Some(before)` in `fibonacci` and build again.

## As WebAssembly

```sh
rattle mir  --crate-name wasi_calc ... examples/wasi_calc/src/main.rt
rattle wasm --unproved --crate-name wasi_calc --output wasi_calc.wasm wasi_calc.mir ... wasi.mir
python3 examples/wasi_calc/tests/e2e.py wasi_calc.wasm --runner wasmedge
```

The theorem is about the source and the x86-64 executable that Bazel links. No theorem covers [the WebAssembly backend](../../compiler/backend/wasm/README.md), which is why its step needs `--unproved`. So the module runs code that was proved free of overflows, by way of a translation that is only tested: the 49 cases of `tests/e2e.py` pass on both.
