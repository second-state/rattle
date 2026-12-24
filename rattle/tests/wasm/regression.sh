#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Run the program_test inventory and save both reports, including on failure.
set -euo pipefail
cd "$(dirname "$0")/../.."

files=$(git grep -l 'program_test(' -- '**/BUILD.bazel')
mapfile -t builds <<< "$files"
labels=$(tests/wasm/run.sh --list "${builds[@]}")
mkdir -p build/wasm/tests
work=build/wasm/tests

# These tests spend most of their time in arithmetic, memory or Unicode
# loops. Compile them before execution instead of relaxing their timeouts.
jit=(
  library/heap/tests/stress:stress library/heap/tests/zeros:zeros
  library/std/tests/float_error:float_error tests/dialect/tree_model:tree_model
  tests/library/collections:refused tests/library/parsing:float_rounding
  tests/library/pointers:locked_objects tests/library/pointers/heap:reuse
  tests/library/simd:floats tests/library/slice_blocks:lawful tests/library/slice_blocks:loose
  tests/library/text:byte_search tests/library/text:escapes tests/library/text:unicode
  tests/wasm/late_threads:late_threads
)
mapfile -t interpreted < <(grep -Fvx -f <(printf '%s\n' "${jit[@]}") <<< "$labels")
status=0
for mode in interpreter jit; do
  if [ "$mode" = jit ]; then targets=("${jit[@]}"); else targets=("${interpreted[@]}"); fi
  WASMEDGE_MODE=$mode tests/wasm/run.sh "${targets[@]}" | tee "$work/inventory.$mode" || status=1
done

# A rename, lost job or duplicate must not silently reduce coverage.
diff -u <(sort <<< "$labels") <(awk '$1 ~ /:/ {print $1}' "$work"/inventory.{interpreter,jit} | sort)
exit "$status"
