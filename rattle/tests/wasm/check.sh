#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# The same checks locally and in CI. --quick works before building the compiler.
set -euo pipefail
cd "$(dirname "$0")/../.."

case "$*" in
  --quick) suite=quick ;;
  --runtime) suite=runtime ;;
  "") suite=all ;;
  *) echo "usage: tests/wasm/check.sh [--quick | --runtime]" >&2; exit 2 ;;
esac
if [ "$suite" != quick ]; then
  if [ ! -x build/wasm/compiler/wasm_compiler ] || [ ! -f build/wasm/libraries/wasi.mir ]; then
    echo "Run ./wasm.sh setup COMPILER first, or use tests/wasm/check.sh --quick." >&2
    exit 1
  fi
  # Never leave a passing report from an earlier run if this one stops early.
  mkdir -p build/wasm/tests
  rm -f build/wasm/tests/report.{interpreter,jit}
fi

"${WASMEDGE:-wasmedge}" --version
if [ "$suite" != runtime ]; then
  python3 -B tests/wasm/scripts.py
  for mode in interpreter jit; do
    echo "Checking imports and runner in $mode mode"
    WASMEDGE_MODE=$mode python3 tests/wasm/imports.py
    WASMEDGE_MODE=$mode tests/wasm/runner.sh
  done
  if [ "$suite" = quick ]; then exit 0; fi
fi

# CI runs the first three suites in separate jobs. Require the checker
# for the two output contracts even when running only the runtime job.
if [ "$suite" = runtime ] || [ -n "${ANTT:-}" ] || [ -x build/cargo/release/antt ]; then
  if [ "$suite" = all ]; then
    python3 -B tests/wasm/proofs.py
    python3 -B tests/wasm/certificates.py
    python3 -B tests/wasm/machine.py
  fi
  python3 -B tests/wasm/hello.py
  python3 -B tests/wasm/write_all.py
else
  echo "Local runtime tests only. Set ANTT to check the refinement proofs."
fi
python3 -B tests/wasm/finish.py

# Inspect the linked stack bounds independently of WasmEdge's call-depth limit.
stack=build/wasm/tests/stack.wasm
for size in 134217728 4096; do
  options=()
  if [ "$size" = 4096 ]; then options=(--stack-size "$size"); fi
  ./wasm.sh tests/config:deeper_fits_the_default "$stack" "${options[@]}"
  globals=$(wasm-objdump -x -j global "$stack")
  grep -Fxq " - global[0] i32 mutable=1 - init i32=$((1024 + size))" <<< "$globals"
  grep -Fxq ' - global[1] i32 mutable=1 - init i32=1024' <<< "$globals"
done

# A skipped socket test must not be hidden by a passing hello.
targets=(
  tests/programs/hello:hello tests/wasm/peers:peers tests/wasm/sockets:sockets
  tests/config:huge_thread tests/config:huge_scoped_thread tests/config:refused_builder
  tests/config:small_thread tests/config:whole_stack tests/config:in_main_overflows
  tests/config:in_main_finishes tests/config:in_thread_overflows_the_default
  tests/library/threads/dialect:nesting
  tests/library/threads/dialect:refused
)
for mode in interpreter jit; do
  echo "Checking Rattle programs in $mode mode"
  WASMEDGE_MODE=$mode tests/wasm/host.sh
  WASMEDGE_MODE=$mode tests/wasm/exports.sh
  report=build/wasm/tests/report.$mode
  WASMEDGE_MODE=$mode tests/wasm/run.sh "${targets[@]}" | tee "$report"
  for target in "${targets[@]}"; do
    grep -Fxq "$target ok" "$report" || { echo "missing pass for $target" >&2; exit 1; }
  done
done
python3 tests/wasm/imports.py --compiled build/wasm/host/host.wasm \
  build/wasm/tests/tests.programs.hello.hello/hello.wasm
WASMEDGE_MODE=interpreter tests/wasm/examples.sh
for mode in jit aot; do
  WASMEDGE_MODE=$mode tests/wasm/examples.sh --built
done
