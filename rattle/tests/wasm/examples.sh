#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles the examples of examples/WASM.md to WebAssembly and tests them on WasmEdge: the end-to-end tests
# of the calculator and of the web framework, the limits of the server in one file, and a request or a command
# for each of the others.
#
#   WASMEDGE_MODE=interpreter|jit|aot tests/wasm/examples.sh [--built]
#
# `./wasm.sh setup` has to have run. WASMEDGE is the command to run a module with, by default `wasmedge`, and
# PORT is the first of the two ports that the servers listen on, by default 18080.

set -euo pipefail
cd "$(dirname "$0")/../.."

work=$PWD/build/wasm/examples
mkdir -p "$work"
export WASMEDGE=${WASMEDGE:-wasmedge}
export WASMEDGE_MODE=${WASMEDGE_MODE:-interpreter}
runner=$PWD/tests/wasm/engine.sh
PORT=${PORT:-18080}

fail() {
  echo "failed: $1" >&2
  exit 1
}

[[ $PORT =~ ^[1-9][0-9]{0,4}$ && $PORT -lt 65535 ]] || fail "PORT must be between 1 and 65534"
case $WASMEDGE_MODE in interpreter|jit|aot) ;; *) fail "invalid WASMEDGE_MODE" ;; esac
case "$*" in ""|--built) ;; *) fail "usage: tests/wasm/examples.sh [--built]" ;; esac
if [[ $WASMEDGE == */* ]]; then WASMEDGE=$(realpath "$WASMEDGE"); fi
if [[ $WASMEDGE_MODE == aot ]]; then mkdir -p "$work/aot"; fi

for label in examples/wasi_calc:wasi_calc examples/wasi_text:wasi_text examples/wasi_tui:wasi_tui \
  examples/wasi_http:wasi_http examples/web/demo:web_demo; do
  file=${label#*:}.wasm
  if [ "$#" = 0 ]; then ./wasm.sh "$label" "$work/$file"; fi
  if [[ $WASMEDGE_MODE == aot ]]; then
    "$WASMEDGE" compile --wasm-2 --log-level error "$work/$file" "$work/aot/$file"
  fi
done
if [[ $WASMEDGE_MODE == aot ]]; then work=$work/aot; fi

python3 examples/wasi_calc/tests/e2e.py "$work/wasi_calc.wasm" --runner "$runner"
python3 examples/web/tests/e2e.py "$work/web_demo.wasm" --runner "$runner" --port "$PORT"

got=$(echo "Hello, wide World" | "$runner" "$work/wasi_text.wasm" reverse)
[ "$got" = "dlroW ediw ,olleH" ] || fail "wasi_text reversed a line to: $got"

got=$(printf 'add water the plants\ndone 3\ndone 4\nclear\nquit\n' | "$runner" "$work/wasi_tui.wasm")
[[ $got == *"water the plants"*"4/4 done"*"nothing to do"*bye* ]] || fail "wasi_tui didn't finish its tasks"

port=$((PORT + 1))
log=$(mktemp "$work/wasi_http.log.XXXXXXXX")
"$runner" "$work/wasi_http.wasm" "$port" > "$log" 2>&1 &
server=$!
stop_server() {
  local status=$?
  kill "$server" 2> /dev/null || true
  wait "$server" 2> /dev/null || true
  if [ "$status" != 0 ]; then cat "$log" >&2; fi
  mv "$log" "$work/wasi_http.log"
}
trap stop_server EXIT

# Only our child's post-bind message establishes that we are testing the new module.
deadline=$((SECONDS + 60))
until grep -Fxq "listening on port $port" "$log"; do
  kill -0 "$server" 2> /dev/null || fail "wasi_http exited before listening on port $port"
  [ "$SECONDS" -lt "$deadline" ] || fail "wasi_http timed out starting on port $port"
  sleep 0.1
done
kill -0 "$server" 2> /dev/null || fail "wasi_http exited at startup"
python3 examples/wasi_http/tests/limits.py "$port" || fail "wasi_http doesn't keep its limits"
kill -0 "$server" 2> /dev/null || fail "wasi_http exited during the tests"

echo "the examples pass in $WASMEDGE_MODE mode"
