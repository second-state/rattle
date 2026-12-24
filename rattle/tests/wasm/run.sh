#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles program_test targets to WebAssembly and checks their output and status on WasmEdge.
#
#   tests/wasm/run.sh [--list | --include-manual] [FOLDER|BUILD.bazel|FOLDER:NAME]..
#
# --list needs only Python. To run the tests, first run ./wasm.sh setup.
# WASMEDGE is the command to run a module with. WASMEDGE_MODE selects the run mode.
# SECONDS_EACH bounds each step.

set -euo pipefail
shopt -s inherit_errexit
cd "$(dirname "$0")/../.."

mode=run
case ${1:-} in
  --list | --include-manual) mode=$1; shift ;;
esac
[ $# -gt 0 ] || set -- tests/first_programs/*/BUILD.bazel

# Resolve every call before starting any jobs, so a discovery error fails the run.
targets=$(mktemp)
trap 'rm -f "$targets"' EXIT
python3 compiler/cli/wasm/targets.py --tests "$@" > "$targets"
if [ "$mode" = --list ]; then
  awk '!/^\t/' "$targets"
  exit
fi
mapfile -t labels < <(grep -v $'^\t' "$targets")

work=$PWD/build/wasm/tests
mkdir -p "$work"
if [ -x "${WASMEDGE:-}" ]; then
  engine=("$WASMEDGE")
else
  read -r -a engine <<< "${WASMEDGE:-wasmedge}"
fi
limit=(timeout -k 5 "${SECONDS_EACH:-600}")

# WasmEdge traps for a program that would die of a signal. Its own limit on call depth is in bytes.
TRAPPED=134
CALL_BYTES=$((1 << 30))

attributes_of() {
  awk -v label="$1" '!/^\t/ { on = $0 == label; next } on { print substr($0, 2) }' "$targets"
}

# run_test FOLDER NAME REASON: distinguish failures of the tools from program mismatches.
run_test() (
  local reason=$3
  declare -A values
  while IFS= read -r line; do values[${line%%$'\t'*}]=${line#*$'\t'}; done < <(attributes_of "$1:$2")
  for attribute in cc_deps rust_deps uses_core processor signal table_space; do
    [ -z "${values[$attribute]+set}" ] || { echo "skipped: it has $attribute"; return; }
  done
  if [[ $mode != --include-manual && $'\t'${values[tags]:-}$'\t' == *$'\tmanual\t'* ]]; then
    echo "skipped: manual test"
    return
  fi
  input=/dev/null output=/dev/null
  [ -z "${values[input]:-}" ] || input=$1/${values[input]}
  [ -z "${values[output]:-}" ] || output=$1/${values[output]}
  if [ ! -r "$input" ] || [ ! -r "$output" ]; then
    echo "skipped: Bazel makes its input or output"
    return
  fi

  folder=$work/${1////.}.$2 module=$work/${1////.}.$2/$2.wasm
  rm -rf "$folder"
  mkdir -p "$folder"
  # A finite RLIMIT_STACK overrides the linked size on Linux. Apply it to
  # the guest, never to the compiler or to the WasmEdge process.
  stack=()
  IFS=$'\t' read -r -a limits <<< "${values[ulimits]:-}"
  for setting in "${limits[@]}"; do
    if [[ $setting =~ ^-s\ ([1-9][0-9]{0,6})$ ]] && (( BASH_REMATCH[1] < 1048576 )); then
      stack=(--stack-size "$(( BASH_REMATCH[1] * 1024 ))")
    fi
  done
  "${limit[@]}" ./wasm.sh "$1:$2" "$module" "${stack[@]}" > "$folder/compiler" 2>&1 || {
    got=$?
    if [ "$got" = 124 ]; then
      echo "failed: compilation timed out"
    elif [ "$got" = 1 ] && [[ $reason == compile:* ]] && grep -Fq -- "${reason#compile: }" "$folder/compiler"; then
      echo "unsupported: $reason"
    else
      echo "failed: compilation exited with $got: $(grep -m 1 error "$folder/compiler" || tail -n 1 "$folder/compiler")"
    fi
    return
  }

  # An invalid module can give the same exit status as a successful test.
  "${limit[@]}" "${engine[@]}" validate --wasm-2 "$module" > "$folder/validation" 2>&1 || {
    echo "failed: validation exited with $?: $(head -n 1 "$folder/validation")"
    return
  }

  options=(--dir ".:$PWD:readonly" --dir /dev)
  if [ -n "${WASMEDGE_MODE:-}" ]; then options+=(--run-mode "$WASMEDGE_MODE"); fi
  if [ "$1:$2" = tests/wasm/sockets:sockets ]; then
    # AF_UNIX uses a short host path. WASI must see the same path to unlink it.
    scratch=$(mktemp -d /tmp/rattle.XXXXXXXX)
    trap 'rm -rf "$scratch"' EXIT
    options+=(--allow-af-unix)
  else
    scratch=$folder/scratch
    mkdir -p "$scratch"
  fi
  options+=(--dir "$scratch")
  arguments=("$scratch")
  if [ "${values[arguments]+set}" ]; then
    mapfile -t -d $'\t' arguments < <(printf '%s\t' "${values[arguments]}")
  fi
  if [ "${values[variables]:-}" ]; then
    # The first word says that it is a dict.
    mapfile -t -d $'\t' words < <(printf '%s\t' "${values[variables]}")
    for ((i = 1; i < ${#words[@]}; i += 2)); do options+=(--env "${words[i]}=${words[i + 1]}"); done
  fi
  status=${values[status]:-0}
  case $status in PANICKED | OVERFLOWED) status=$TRAPPED ;; esac

  # WasmEdge logs errors on stdout, including for traps that some programs expect.
  log=error
  [ "$status" != "$TRAPPED" ] || log=off
  # A guest can return any byte, including timeout's own 124. Collect its status separately.
  # A few known cooperative scheduling cycles cannot make progress. Keep
  # the normal compile and validation limits even for those programs.
  if [[ $reason == timeout:* && -n ${WAIT_SECONDS:-} ]]; then limit=(timeout -k 5 "$WAIT_SECONDS"); fi
  got=$("${limit[@]}" bash -c '"$@" >&3; echo $?' _ "${engine[@]}" --log-level "$log" \
    --stack-size-limit "$CALL_BYTES" "${options[@]}" "$module" "${arguments[@]}" \
    < "$input" 3> "$folder/output" 2> "$folder/errors") || {
    case $? in
      124) echo "timeout: execution timed out" ;;
      *) echo "failed: could not run WasmEdge" ;;
    esac
    return
  }
  if [ "$got" = 1 ] && grep -aqF '[error] instantiation failed:' "$folder/output"; then
    echo "failed: WasmEdge could not instantiate the module"
  elif [ "$got" != "$status" ]; then
    echo "mismatch: it exited with $got, expected $status: $(grep -m 1 . "$folder/errors" || true)"
  elif ! cmp -s "$output" "$folder/output"; then
    echo "mismatch: its output is different: $(cmp "$output" "$folder/output" 2>&1 || true)"
  else
    echo ok
  fi
)

report() {
  local outcome reason
  reason=$(awk -v label="$1:$2" '$1 == label { print substr($0, length(label) + 2) }' tests/wasm/unsupported.txt)
  outcome=$(run_test "$1" "$2" "$reason")
  case $outcome in
    ok) [ -z "$reason" ] || outcome="failed: it passes, but unsupported.txt has it" ;;
    mismatch:* | timeout:*)
      local expected=${reason%%:*}
      if [[ $expected == exit=* && $outcome == "mismatch: it exited with ${expected#exit=},"* ||
            $expected == output && $outcome == "mismatch: its output is different:"* ||
            $expected == timeout && $outcome == timeout:* ||
            $expected == wait && $outcome == "mismatch: it exited with 134,"*"this thread waits for one that can't run before it ends" ]]; then
        outcome="unsupported: $reason ($outcome)"
      else
        outcome="failed:${outcome#*:}"
      fi ;;
  esac
  printf '%s:%s %s\n' "$1" "$2" "$outcome"
}

jobs=0 most_jobs=$(nproc)
for label in "${labels[@]}"; do
  if [ "$jobs" -ge "$most_jobs" ]; then
    wait -n || true  # A missing result also fails the count below.
    jobs=$((jobs - 1))
  fi
  report "${label%:*}" "${label#*:}" &
  jobs=$((jobs + 1))
done > "$work/report"
wait

sort "$work/report"
awk -v expected="${#labels[@]}" '{ count[$2]++ } END {
  printf "%d ok, %d failed, %d unsupported, %d skipped\n",
    count["ok"], count["failed:"], count["unsupported:"], count["skipped:"]
  if (NR != expected) { print "incomplete report"; exit 1 }
  exit count["ok"] == 0 || count["failed:"] > 0 }' "$work/report"
