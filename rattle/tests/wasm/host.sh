#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles tests/wasm/host, which calls each function that WasmEdge has for WASI, and compares what it
# prints with tests/wasm/host/expected.txt.
#
#   tests/wasm/host.sh
#
# `./wasm.sh setup` has to have run. WASMEDGE is the command to run a module with, by default `wasmedge`.

set -euo pipefail
cd "$(dirname "$0")/../.."

work=$PWD/build/wasm/host
mkdir -p "$work"
WASMEDGE=${WASMEDGE:-wasmedge}
options=()
if [ -n "${WASMEDGE_MODE:-}" ]; then options+=(--run-mode "$WASMEDGE_MODE"); fi

./wasm.sh tests/wasm/host:host "$work/host.wasm"
timeout -k 5 "${SECONDS_EACH:-60}" "$WASMEDGE" validate --wasm-2 "$work/host.wasm"

# A socket of the `AF_UNIX` family gets a path on the host, which has to be short.
scratch=$(mktemp -d /tmp/rattle.XXXXXX)
trap 'rm -rf "$scratch"' EXIT

status=0
timeout -k 5 "${SECONDS_EACH:-60}" "$WASMEDGE" "${options[@]}" --log-level error --allow-af-unix --env HOST_TEST=yes \
  --env "HOST_SCRATCH=$scratch" --dir "/scratch:$scratch" \
  "$work/host.wasm" one two > "$work/output" || status=$?

[ "$status" != 124 ] || { echo "failed: the host test timed out" >&2; exit 1; }
diff tests/wasm/host/expected.txt "$work/output" || { echo "failed: the output is different" >&2; exit 1; }
[ "$status" = 42 ] || { echo "failed: it exited with $status, not with the 42 that it gave proc_exit" >&2; exit 1; }
shopt -s dotglob nullglob
for file in "$scratch"/*; do
  [[ $file == "$scratch/socket" && -S $file ]] || { echo "failed: it left $file behind" >&2; exit 1; }
done
echo "the host's functions pass: $(grep -c . "$work/output") lines"
