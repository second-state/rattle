#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles programs to WebAssembly and runs them on WasmEdge. The programs are those that other tests
# compile for x86-64: each `program_test` in these folders, with its input, arguments, output and status.
#
#   tests/wasm/run.sh [FOLDER]..
#
# `./wasm.sh setup` has to have run. WASMEDGE is the command to run a module with, by default `wasmedge`, and
# SECONDS_EACH is how long one may take. The tests in unsupported.txt have to fail.
#
# This reads a BUILD.bazel without evaluating it, so it can't run a test whose name that computes, as a loop
# does. Each call that makes such tests is reported once, as `FOLDER:? unseen`.

set -euo pipefail
cd "$(dirname "$0")/../.."

[ $# -gt 0 ] || set -- tests/first_programs/*/

work=$PWD/build/wasm/tests
mkdir -p "$work"
WASMEDGE=${WASMEDGE:-wasmedge}

# What WasmEdge exits with when a module traps. A program that would die of a signal does that here.
TRAPPED=134

# WasmEdge has a limit on how deep calls nest, in bytes. Some of these programs ask for a stack this large.
CALL_BYTES=$((1 << 30))

attributes_of() {
  awk -f compiler/cli/wasm/targets.awk "$1/BUILD.bazel" |
    awk -v name="$2" -F '\t' '!/^\t/ { on = $1 == "program_test" && $2 == name; next } on { print substr($0, 2) }'
}

# run_test FOLDER NAME: prints `ok`, or else what went wrong.
run_test() (
  set +e
  declare -A values
  while IFS= read -r line; do values[${line%%$'\t'*}]=${line#*$'\t'}; done < <(attributes_of "$1" "$2")
  for attribute in cc_deps rust_deps uses_core processor signal loopback table_space program; do
    [ -z "${values[$attribute]:-}" ] || { echo "skipped: it has $attribute"; return; }
  done
  input=/dev/null output=/dev/null
  [ -z "${values[input]:-}" ] || input=$1/${values[input]}
  [ -z "${values[output]:-}" ] || output=$1/${values[output]}
  [ -r "$input" ] && [ -r "$output" ] || { echo "skipped: Bazel makes its input or output"; return; }

  folder=$work/${1////.}.$2 module=$work/${1////.}.$2/$2.wasm
  rm -rf "$folder"
  mkdir -p "$folder/scratch"
  ./wasm.sh "$1:$2" "$module" > "$folder/compiler" 2>&1 ||
    { echo "failed: it doesn't compile: $(grep -m 1 error "$folder/compiler" || tail -n 1 "$folder/compiler")"; return; }

  options=(--dir ".:$PWD:readonly" --dir /dev --dir "$folder/scratch") arguments=("$folder/scratch")
  if [ "${values[arguments]:-}" ]; then
    mapfile -t -d $'\t' arguments < <(printf '%s\t' "${values[arguments]}")
  fi
  if [ "${values[variables]:-}" ]; then
    # The first word says that it is a dict.
    mapfile -t -d $'\t' words < <(printf '%s\t' "${values[variables]}")
    for ((i = 1; i < ${#words[@]}; i += 2)); do options+=(--env "${words[i]}=${words[i + 1]}"); done
  fi
  status=${values[status]:-0}
  case $status in PANICKED | OVERFLOWED) status=$TRAPPED ;; esac

  # WasmEdge's log goes to the standard output, after the program's own.
  timeout "${SECONDS_EACH:-600}" $WASMEDGE --log-level off --stack-size-limit "$CALL_BYTES" "${options[@]}" \
    "$module" "${arguments[@]}" < "$input" > "$folder/output" 2> "$folder/errors"
  got=$?
  if [ $got != "$status" ]; then
    echo "failed: it exited with $got, not $status: $(grep -v '^$' "$folder/errors" | head -n 1)"
  elif ! cmp -s "$output" "$folder/output"; then
    echo "failed: its output is different: $(cmp "$output" "$folder/output" 2>&1)"
  else
    echo ok
  fi
)

report() {
  local outcome reason
  outcome=$(run_test "$1" "$2")
  reason=$(sed -n "s|^$1:$2 ||p" tests/wasm/unsupported.txt)
  case $reason,$outcome in
  ,* | *,skipped:*) ;;
  *,ok) outcome="failed: it passes, but unsupported.txt has it" ;;
  *) outcome="unsupported: it $reason" ;;
  esac
  printf '%s:%s %s\n' "$1" "$2" "$outcome"
}

jobs=0 most_jobs=$(nproc)
for folder in "$@"; do
  folder=${folder%/}
  mapfile -t names < <(awk -f compiler/cli/wasm/targets.awk "$folder/BUILD.bazel" | sed -n 's/^program_test\t//p')
  # No call may be left out without a word.
  calls=$(awk '{ sub(/#.*/, ""); count += gsub(/program_test\(/, "") } END { print count + 0 }' "$folder/BUILD.bazel")
  [ "$calls" = ${#names[@]} ] || echo "$folder:? failed: targets.awk reads ${#names[@]} of its $calls calls"
  for name in "${names[@]}"; do
    if [ "$name" = "?" ]; then
      echo "$folder:? unseen: Bazel computes the names of its tests"
      continue
    fi
    if [ "$jobs" -ge "$most_jobs" ]; then
      wait -n || true
      jobs=$((jobs - 1))
    fi
    report "$folder" "$name" &
    jobs=$((jobs + 1))
  done
done > "$work/report"
wait

sort "$work/report"
awk '{ count[$2]++ } END {
  printf "%d ok, %d failed, %d unsupported, %d skipped, %d unseen\n",
    count["ok"], count["failed:"], count["unsupported:"], count["skipped:"], count["unseen:"]
  exit count["ok"] == 0 || count["failed:"] > 0 }' "$work/report"
