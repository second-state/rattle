#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles the examples of examples/WASM.md to WebAssembly and tests them on WasmEdge: the end-to-end tests
# of the calculator and of the web framework, the limits of the server in one file, and a request or a command
# for each of the others.
#
#   tests/wasm/examples.sh
#
# `./wasm.sh setup` has to have run. WASMEDGE is the command to run a module with, by default `wasmedge`, and
# PORT is the first of the two ports that the servers listen on, by default 18080.

set -euo pipefail
cd "$(dirname "$0")/../.."

work=$PWD/build/wasm/examples
mkdir -p "$work"
WASMEDGE=${WASMEDGE:-wasmedge}
PORT=${PORT:-18080}

fail() {
  echo "failed: $1" >&2
  exit 1
}

for label in examples/wasi_calc:wasi_calc examples/wasi_text:wasi_text examples/wasi_tui:wasi_tui \
  examples/wasi_http:wasi_http examples/web/demo:web_demo; do
  ./wasm.sh "$label" "$work/${label#*:}.wasm"
done

python3 examples/wasi_calc/tests/e2e.py "$work/wasi_calc.wasm" --runner "$WASMEDGE"
python3 examples/web/tests/e2e.py "$work/web_demo.wasm" --runner "$WASMEDGE" --port "$PORT"

got=$(echo "Hello, wide World" | $WASMEDGE "$work/wasi_text.wasm" reverse)
[ "$got" = "dlroW ediw ,olleH" ] || fail "wasi_text reversed a line to: $got"

got=$(printf 'add water the plants\nquit\n' | $WASMEDGE "$work/wasi_tui.wasm")
[[ $got == *"water the plants"* && $got == *bye* ]] || fail "wasi_tui didn't show a task and then leave"

$WASMEDGE "$work/wasi_http.wasm" $((PORT + 1)) > "$work/wasi_http.log" 2>&1 &
server=$!
trap 'kill $server 2> /dev/null || true' EXIT
got=$(python3 - $((PORT + 1)) << 'END'
import sys, time, urllib.request
for attempt in range(50):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{sys.argv[1]}/upper", b"some text", timeout=5) as answer:
            print(answer.read().decode())
        break
    except OSError:
        time.sleep(0.2)
END
)
[ "$got" = "SOME TEXT" ] || fail "wasi_http answered: $got"
python3 examples/wasi_http/tests/limits.py $((PORT + 1)) || fail "wasi_http doesn't keep its limits"

echo "the examples pass"
