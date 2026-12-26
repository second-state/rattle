#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles tests/wasm/exports with `--export`, and calls the exported functions by their names with WasmEdge's
# `--reactor`. It also checks what the compiler says about a function that it can't export.
#
#   tests/wasm/exports.sh
#
# `./wasm.sh setup` has to have run. WASMEDGE is the command to run a module with, by default `wasmedge`.

set -euo pipefail
cd "$(dirname "$0")/../.."

work=$PWD/build/wasm/exports
mkdir -p "$work"
WASMEDGE=${WASMEDGE:-wasmedge}
options=()
if [ -n "${WASMEDGE_MODE:-}" ]; then options+=(--run-mode "$WASMEDGE_MODE"); fi
source=tests/wasm/exports/exports.rt
module=$work/exports.wasm

fail() {
  echo "failed: $1" >&2
  exit 1
}

# gives WANTED NAME ARGUMENT..: the results, each on a line of its own, as words.
gives() {
  local got
  got=$(timeout -k 5 "${SECONDS_EACH:-60}" "$WASMEDGE" "${options[@]}" --log-level error --reactor "$module" "${@:2}" | xargs)
  [ "$got" = "$1" ] || fail "${*:2} gave '$got', not '$1'"
}

# refuses MESSAGE OPTION..: the compiler's error.
refuses() {
  local got
  if got=$(./wasm.sh "$source" "$work/refused.wasm" "${@:2}" 2>&1); then fail "${*:2} compiled"; fi
  [[ $got == *"$1"* ]] || fail "${*:2} said: $got"
}

./wasm.sh "$source" "$module" --export sum --export wide --export filled --export last --export nothing \
  --export inner::deep --export first::same
timeout -k 5 "${SECONDS_EACH:-60}" "$WASMEDGE" validate --wasm-2 "$module"

gives 42 sum 2 40
gives "7 5" wide 5
gives 1 deep 0
gives 1 same
gives "" nothing
got=$("$WASMEDGE" "${options[@]}" --log-level error --reactor "$module" filled 3 65 | xargs)
[[ $got =~ ^[1-9][0-9]*\ [0-9]+\ 3$ ]] || fail "filled gave '$got', not an address, a capacity and 3"
got=$("$WASMEDGE" "${options[@]}" --log-level error --reactor "$module" allocate 70000 | xargs)
[[ $got =~ ^[1-9][0-9]*$ ]] || fail "allocate gave '$got', not an address"
# No bytes are read from an empty slice, whatever its address.
gives 0 last 0 0

if command -v wasm-objdump > /dev/null; then
  exports=$(wasm-objdump -x -j export "$module" | sed -n 's/.* -> //p' | xargs)
  [ "$exports" = 'memory sum wide filled last nothing deep same allocate' ] \
    || fail "the module exports $exports"
  [ "$(wasm-objdump -x -j import "$module" | grep -c ' <- ')" = 0 ] || fail "the module imports something"
fi

refuses "has no function \`missing\` to export" --export missing
refuses 'needs a function' --export
refuses 'needs a function' --export --export sum
refuses 'must take and return nothing' --export _initialize
refuses "\`same\` to export is both \`exports::first::same\` and \`exports::second::same\`" --export same
refuses 'takes or gives a value of more than 32 bytes' --export large
refuses 'has generic parameters' --export generic
refuses "the module has an export \`allocate\` of its own" --export allocate
refuses "two exported functions are called \`same\`" --export first::same --export second::same
refuses 'must be defined in the crate'"'"'s root'

# The host can call an export without calling `_start`, even when there is a main.
module=$work/environment.wasm
./wasm.sh "$source" "$module" --export mode_length
gives 0 mode_length
options+=(--env MODE=test)
gives 4 mode_length

module=$work/with_main.wasm
./wasm.sh tests/wasm/exports/with_main.rt "$module" --export doubled --export argument_count
status=0
"$WASMEDGE" "${options[@]}" --log-level error "$module" || status=$?
[ "$status" = 8 ] || fail "the program exited with $status, not with 8"
gives 42 doubled 21
# WasmEdge passes the module name and the exported function name.
gives 2 argument_count

echo "the exported functions pass"
