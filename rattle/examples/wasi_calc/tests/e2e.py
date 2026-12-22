#!/usr/bin/env python3
# Copyright 2026 Anthropic PBC
# SPDX-License-Identifier: Apache-2.0
"""e2e.py PROGRAM [--runner wasmedge]

Runs the calculator on each line below and checks what it prints and how it exits. PROGRAM is the
WebAssembly module, for WasmEdge, or the native executable with `--runner ""`."""
import os, subprocess, sys

ARGS = sys.argv[1:]
PROGRAM = os.path.abspath(ARGS[0])
RUNNER = ARGS[ARGS.index("--runner") + 1] if "--runner" in ARGS else "wasmedge"
USAGE = "usage: calc eval EXPRESSION | fib INDEX | primes BOUND | stats NUMBER...\n"

def fib(index):
    before, last = 0, 1
    for _ in range(index):
        before, last = last, before + last
    return before

def primes(bound):
    return [n for n in range(2, bound) if all(n % d for d in range(2, int(n ** 0.5) + 1))]

# The arguments, the status, and the output or the error.
CASES = [
    (["eval", "2 * (3 + 4) ^ 2 - 10 / 4"], 0, "2 * (3 + 4) ^ 2 - 10 / 4 = 95.5\n"),
    (["eval", "1+2"], 0, "1+2 = 3\n"),
    (["eval", "1", "+", "2"], 0, "1 + 2 = 3\n"),
    (["eval", "  7  "], 0, "7 = 7\n"),
    (["eval", "2 ^ 3 ^ 2"], 0, "2 ^ 3 ^ 2 = 512\n"),
    (["eval", "-2 ^ 2"], 0, "-2 ^ 2 = 4\n"),
    (["eval", "10 - 4 - 3"], 0, "10 - 4 - 3 = 3\n"),
    (["eval", "100 / 5 / 2"], 0, "100 / 5 / 2 = 10\n"),
    (["eval", "-(1.5 + .5) * 3"], 0, "-(1.5 + .5) * 3 = -6\n"),
    (["eval", "((((1))))"], 0, "((((1)))) = 1\n"),
    (["eval", "0.1 + 0.2"], 0, "0.1 + 0.2 = 0.30000000000000004\n"),
    (["eval", "1 / 3"], 0, "1 / 3 = 0.3333333333333333\n"),
    (["eval", "2 ^ 0.5"], 0, "2 ^ 0.5 = 1.4142135623730951\n"),
    (["eval", "2 ^ 1024"], 0, "2 ^ 1024 = inf\n"),
    (["eval", "2 ^ 1024 - 2 ^ 1024"], 0, "2 ^ 1024 - 2 ^ 1024 = NaN\n"),
    (["eval", "1 / 0"], 2, "division by zero\n"),
    (["eval", "1 / (2 - 2)"], 2, "division by zero\n"),
    (["eval", "2 +"], 2, "the expression ends early\n"),
    (["eval", ""], 2, "the expression ends early\n"),
    (["eval"], 2, "the expression ends early\n"),
    (["eval", "(1"], 2, "a `)` is missing at 2\n"),
    (["eval", "1 2"], 2, "`2` at 2 isn't expected\n"),
    (["eval", "1 + x"], 2, "`x` at 4 isn't expected\n"),
    (["eval", "1.2.3"], 2, "`1.2.3` is no number\n"),
    (["eval", ")"], 2, "`)` at 0 isn't expected\n"),
    (["fib", "0"], 0, "fib(0) = 0\n"),
    (["fib", "1"], 0, "fib(1) = 1\n"),
    (["fib", "2"], 0, "fib(2) = 1\n"),
    (["fib", "10"], 0, "fib(10) = 55\n"),
    (["fib", "150"], 0, f"fib(150) = {fib(150)}\n"),
    (["fib", "186"], 0, f"fib(186) = {fib(186)}\n"),
    (["fib", "187"], 2, "fib(187) doesn't fit in 128 bits\n"),
    (["fib", "4000000000"], 2, "fib(4000000000) doesn't fit in 128 bits\n"),
    (["fib", "x"], 2, "fib needs an index\n"),
    (["fib", "-1"], 2, "fib needs an index\n"),
    (["fib"], 2, "fib needs an index\n"),
    (["primes", "0"], 0, "0 primes below 0: \n"),
    (["primes", "2"], 0, "0 primes below 2: \n"),
    (["primes", "3"], 0, "1 primes below 3: 2\n"),
    (["primes", "50"], 0, "15 primes below 50: 2 3 5 7 11 13 17 19 23 29 31 37 41 43 47\n"),
    (["primes", "5000"], 0, f"{len(primes(5000))} primes below 5000: {' '.join(map(str, primes(5000)))}\n"),
    (["primes", "many"], 2, "primes needs a bound\n"),
    (["stats", "3", "1.5", "8", "4.25", "10"], 0, "count 5  mean 5.3500  deviation 3.1686  least 1.5  most 10\n"),
    (["stats", "7"], 0, "count 1  mean 7.0000  deviation 0.0000  least 7  most 7\n"),
    (["stats", "-1", "1"], 0, "count 2  mean 0.0000  deviation 1.0000  least -1  most 1\n"),
    (["stats", "1", "two"], 2, "`two` is no number\n"),
    (["stats"], 2, "stats needs numbers\n"),
    ([], 2, USAGE),
    (["help"], 2, USAGE),
]

failed = 0
for arguments, status, text in CASES:
    done = subprocess.run(([RUNNER] if RUNNER else []) + [PROGRAM] + arguments, capture_output=True, text=True, timeout=120)
    got = (done.returncode, done.stdout if status == 0 else done.stderr)
    if got != (status, text) or (status == 0 and done.stderr) or (status != 0 and done.stdout):
        failed += 1
        print(f"FAIL calc {' '.join(arguments)}\n   got  {got!r}\n   want {(status, text)!r}")
print(f"{len(CASES) - failed} passed, {failed} failed")
sys.exit(1 if failed else 0)
