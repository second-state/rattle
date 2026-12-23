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

[[ $PORT =~ ^[1-9][0-9]{0,4}$ && $PORT -lt 65535 ]] || fail "PORT must be between 1 and 65534"

for label in examples/wasi_calc:wasi_calc examples/wasi_text:wasi_text examples/wasi_tui:wasi_tui \
  examples/wasi_http:wasi_http examples/web/demo:web_demo; do
  ./wasm.sh "$label" "$work/${label#*:}.wasm"
done

python3 examples/wasi_calc/tests/e2e.py "$work/wasi_calc.wasm" --runner "$WASMEDGE"
python3 examples/web/tests/e2e.py "$work/web_demo.wasm" --runner "$WASMEDGE" --port "$PORT"

got=$(echo "Hello, wide World" | "$WASMEDGE" "$work/wasi_text.wasm" reverse)
[ "$got" = "dlroW ediw ,olleH" ] || fail "wasi_text reversed a line to: $got"

got=$(printf 'add water the plants\nquit\n' | "$WASMEDGE" "$work/wasi_tui.wasm")
[[ $got == *"water the plants"* && $got == *bye* ]] || fail "wasi_tui didn't show a task and then leave"

port=$((PORT + 1))
log=$(mktemp "$work/wasi_http.log.XXXXXXXX")
"$WASMEDGE" "$work/wasi_http.wasm" "$port" > "$log" 2>&1 &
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
deadline=$((SECONDS + 10))
until grep -Fxq "listening on port $port" "$log"; do
  kill -0 "$server" 2> /dev/null || fail "wasi_http exited before listening on port $port"
  [ "$SECONDS" -lt "$deadline" ] || fail "wasi_http timed out starting on port $port"
  sleep 0.1
done
kill -0 "$server" 2> /dev/null || fail "wasi_http exited at startup"
python3 examples/wasi_http/tests/limits.py "$port" || fail "wasi_http doesn't keep its limits"
kill -0 "$server" 2> /dev/null || fail "wasi_http exited during the tests"

echo "the examples pass"
