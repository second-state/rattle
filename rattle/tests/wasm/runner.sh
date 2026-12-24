#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Check discovery, the compiler's arguments and the runner on real WasmEdge.
# Instead of bootstrapping Rattle, a stand-in compiler assembles small modules with WABT.
set -euo pipefail
cd "$(dirname "$0")/../.."

runner=tests/wasm/run.sh
reader=compiler/cli/wasm/targets.py
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
# A checkout whose absolute path is too long for a Unix socket.
work=$root/$(printf '%0110d' 0)
mkdir "$work"

# Real BUILD files exercise tuples, comprehensions with filters, nested loops, globs and dictionaries.
"$runner" --list tests/config/BUILD.bazel tests/library/pointers tests/library/formatting > "$work/list"
grep -Fxq tests/config:hosted_in_main_finishes "$work/list"
grep -Fxq tests/config:large_code_optimized "$work/list"
grep -Fxq tests/library/pointers:locked_objects "$work/list"
grep -Fxq tests/library/formatting:panics "$work/list"
[ "$(grep -c '^tests/library/pointers:raw_owners$' "$work/list")" = 1 ]
if grep -Fxq tests/config:hosted_in_thread_ignores_a_limit_above_memory "$work/list"; then exit 1; fi
"$runner" --list tests/config:huge_thread tests/config:huge_thread tests/wasm/peers:peers > "$work/selected"
printf '%s\n' tests/config:huge_thread tests/wasm/peers:peers | diff -u - "$work/selected"
for target in tests/config:absent tests/wasm/host:host; do
  if "$runner" --list tests/config:huge_thread "$target" > "$work/list" 2> "$work/error"; then exit 1; fi
  grep -Fq "no program test $target" "$work/error"
  [ ! -s "$work/list" ]
done

mkdir -p "$work"/{tests/wasm,compiler/cli/wasm,build/wasm/compiler,cases,failures}
cp "$runner" "$work/tests/wasm/"
cp "$reader" "$work/compiler/cli/wasm/"
cp wasm.sh "$work/"
ln -s "$PWD/library" "$work/library"
cd "$work"
cat > cases/BUILD.bazel <<'BUILD'
load("//tests:defs.bzl", "program_test", "PANICKED")
alias(name = "runtime", actual = select({"//conditions:default": "//library/wasi"}))
[
    program_test(name = name, status = status, root = name + ".wat", deps = [":runtime"])
    for name, status in {"normal": 0, "one": 1, "limit": 124, "trap": PANICKED, "known": 0, "rejected": 0}.items()
]
program_test(name = "foreign", cc_deps = [])
program_test(name = "manual", tags = ["manual"], root = "normal.wat")
BUILD
cat > tests/wasm/unsupported.txt <<'END'
cases:known exit=1: needs a different status
cases:rejected compile: deliberate diagnostic
failures:invalid exit=1: has a runtime limitation
failures:unlinked exit=1: has a runtime limitation
failures:unrelated compile: deliberate diagnostic
failures:unexpected exit=1: should have failed
failures:stuck exit=1: has an unrelated limitation
failures:wrong_exit exit=2: different exit status
failures:wrong_wait wait: different trap
failures:wrong_output output: wrong status
failures:slow timeout: could wait forever
END

echo '(module (func (export "_start")))' > cases/normal.wat
echo '(module (func (export "_start") unreachable))' > cases/trap.wat
cat > cases/one.wat <<'WAT'
(module
  (import "wasi_snapshot_preview1" "proc_exit" (func $exit (param i32)))
  (memory (export "memory") 1)
  (func (export "_start") i32.const 1 call $exit))
WAT
sed 's/i32.const 1 /i32.const 124 /' cases/one.wat > cases/limit.wat
cp cases/one.wat cases/known.wat
touch cases/rejected.wat
cat > build/wasm/compiler/wasm_compiler <<'COMPILER'
#!/usr/bin/env bash
set -eu
step=$1 name=$5 output=$7
case $step in
  interface) touch "$output" "$9" ;;
  mir) cp "${!#}" "$output" ;;
  wasm)
    case $name in
      slow) sleep 30 ;;
      rejected) echo "error: deliberate diagnostic" >&2; exit 1 ;;
      unrelated) echo "error: unrelated" >&2; exit 1 ;;
      invalid) echo broken > "$output"; exit ;;
      stack) printf '%s\n' "$@" > stack.args ;;
    esac
    [ "$(printf '%s\n' "$@" | grep -c '/wasi.mir$')" = 1 ]
    for file in "$@"; do
      if [[ $file == */"$name".mir ]]; then wat2wasm "$file" -o "$output"; exit; fi
    done
    exit 1 ;;
esac
COMPILER
chmod +x build/wasm/compiler/wasm_compiler
mkdir -p build/wasm/libraries
for name in core wasi; do
  touch "build/wasm/libraries/$name.mir"
  echo "library/$name:$name" > "build/wasm/libraries/$name.label"
done
"$runner" cases > report || { cat report; exit 1; }
grep -Fxq '4 ok, 0 failed, 2 unsupported, 2 skipped' report
"$runner" cases:one cases:limit > report || { cat report; exit 1; }
grep -Fxq '2 ok, 0 failed, 0 unsupported, 0 skipped' report

mkdir stack
echo 'program_test(name = "stack", root = "normal.wat", stack_size = 128 << 20)' > stack/BUILD.bazel
cp cases/normal.wat stack/
./wasm.sh stack:stack stack.wasm
grep -A1 -x -- --stack-size stack.args | grep -Fxq 134217728
./wasm.sh stack:stack stack.wasm --stack-size 4096
[ "$(grep -c -x -- --stack-size stack.args)" = 1 ]
grep -A1 -x -- --stack-size stack.args | grep -Fxq 4096
echo 'program_test(name = "stack", root = "normal.wat", stack_size = 0)' > stack/BUILD.bazel
./wasm.sh stack:stack stack.wasm
if grep -Fxq -- --stack-size stack.args; then exit 1; fi

# Inspect the runner's permissions independently of whether this host permits sockets.
mkdir tests/wasm/sockets ordinary
for folder in tests/wasm/sockets ordinary; do
  echo 'program_test(name = "sockets", root = "normal.wat")' > "$folder/BUILD.bazel"
  cp cases/normal.wat "$folder/"
done
cat > "check options" <<'SH'
#!/usr/bin/env bash
set -eu
[ "$1" != validate ] || exit 0
if [ -n "${WASMEDGE_MODE:-}" ]; then [[ " $* " == *" --run-mode $WASMEDGE_MODE "* ]]; fi
scratch=${!#}
[ -d "$scratch" ]
[[ " $* " == *" --dir $scratch "* ]]
if [[ " $* " == *"/tests.wasm.sockets.sockets/sockets.wasm "* ]]; then
  [[ " $* " == *" --allow-af-unix "* ]]
  [ "${#scratch}" -lt 90 ]
  touch "$scratch/socket"
  echo "$scratch" >> paths
else
  [[ " $* " != *" --allow-af-unix "* ]]
  [ "${#scratch}" -gt 107 ]
fi
SH
chmod +x "check options"
for _ in 1 2; do
  WASMEDGE="$PWD/check options" "$runner" tests/wasm/sockets ordinary > report || { cat report; exit 1; }
  grep -Fxq '2 ok, 0 failed, 0 unsupported, 0 skipped' report
  [ ! -e "$(tail -1 paths)" ]
done
[ "$(sort -u paths | wc -l)" = 2 ]

cat > failures/BUILD.bazel <<'BUILD'
[program_test(name = name, root = "normal.wat") for name in ["unexpected", "unrelated"]]
program_test(name = "invalid", status = 1, root = "normal.wat")
program_test(name = "unlinked", status = 1, root = "missing.wat")
program_test(name = "stuck", status = 124, root = "stuck.wat")
program_test(name = "slow", root = "normal.wat")
program_test(name = "wrong_wait", root = "trap.wat")
program_test(name = "wrong_output", root = "one.wat")
program_test(name = "wrong_exit", root = "one.wat")
BUILD
cp cases/{normal,trap,one}.wat failures/
sed 's/proc_exit/missing/' cases/one.wat > failures/missing.wat
echo '(module (func (export "_start") (loop br 0)))' > failures/stuck.wat
if SECONDS_EACH=3 "$runner" --include-manual failures cases > report; then exit 1; fi
grep -q '^failures:unexpected failed: it passes' report
grep -q '^failures:unrelated failed: compilation' report
grep -q '^failures:invalid failed: validation' report
grep -q '^failures:unlinked failed: WasmEdge could not instantiate' report
grep -q '^failures:stuck failed: execution timed out' report
grep -q '^failures:slow failed: compilation timed out' report
for bad in wrong_exit wrong_wait wrong_output; do grep -q "^failures:$bad failed:" report; done
grep -Fxq '5 ok, 9 failed, 2 unsupported, 1 skipped' report

echo 'program_test(name = unknown())' >> failures/BUILD.bazel
if "$runner" --list cases failures > report 2> errors; then exit 1; fi
grep -q 'unsupported expression' errors
[ ! -s report ]
echo "WasmEdge runner checks passed"
