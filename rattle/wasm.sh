#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles Rattle programs to WebAssembly modules, which WasmEdge and other hosts of WASI's first preview
# can run. Only the explicit verification commands check certificates.
#
#   ./wasm.sh setup COMPILER           builds what the other two need, with build/rattle or an earlier stage
#   ./wasm.sh runtime library/wasi     rebuilds the runtime alone
#   ./wasm.sh SOURCE.rt OUTPUT.wasm    compiles a program that needs only the standard library
#   ./wasm.sh FOLDER:NAME OUTPUT.wasm  compiles the program that a BUILD.bazel calls so
#   ./wasm.sh verify-mir INPUT OUTPUT  checks a constant return or one literal write before publishing
#   ./wasm.sh recheck-mir INPUT OUTPUT  verifies an existing module and report against fresh MIR
#   Add --expect BYTE, --overflow or --cycle PREFIX PERIOD to verify ordinary code by execution replay.
#
#   ./wasm.sh verify-write-all INPUT OUTPUT   checks the descriptor write_all contract
#   ./wasm.sh recheck-write-all INPUT OUTPUT  rechecks a saved contract certificate
#
# Words after these are options of the last step, such as `--stack-size BYTES`. Each `--export NAME` makes a
# function of the crate one that the host calls by its name, and a crate that has one needs no `main`.

set -euo pipefail
shopt -s inherit_errexit
here=$PWD
cd "$(dirname "$0")"

libraries=build/wasm/libraries
compiler=build/wasm/compiler/wasm_compiler
standard=(library/core library/os library/access library/heap library/global library/alloc library/std)
most_jobs=$(nproc)

fail() {
  echo "error: $1" >&2
  exit 1
}

# A path of the command line counts from where this was started.
absolute() {
  case $1 in
  /*) echo "$1" ;;
  *) echo "$here/$1" ;;
  esac
}

# Read the graph once, before starting any jobs. Labels come after their dependencies.
read_crates() {
  python3 compiler/cli/wasm/targets.py --crates "$@" > "$scratch/targets"
  mapfile -t labels < <(grep -v $'^\t' "$scratch/targets")
}

# attribute LABEL NAME: its words, one a line.
attribute() {
  awk -v label="$1" -v name="$2" -F '\t' '
    !/^\t/ { on = $0 == label; next }
    on && $2 == name { for (i = 3; i <= NF; i++) print $i }
  ' "$scratch/targets"
}

# A crate's name. What follows a dot tells apart targets that build it in different ways.
name_of() {
  local name=${1#*:}
  echo "${name%%.*}"
}

root_of() {
  local folder=${1%:*} root
  root=$(attribute "$1" root)
  for root in ${root:+"$folder/${root#:}"} "$folder"/src/{main,lib}.{rt,rs} "build/$folder/src/lib.rt"; do
    [ ! -f "$root" ] || { echo "$root"; return; }
  done
  fail "$1 has no root module"
}

# step COMPILER STEP NAME OUTPUT ARGUMENT..
step() {
  "$1" "$2" --library-crates core,os,access,heap,global,alloc,std --crate-name "$3" --output "$4" "${@:5}"
}

# The file that a crate's outputs are named after. A library that setup builds is shared.
stem_of() {
  local shared=$libraries/${1#*:}
  if [ "$2" != "$libraries" ] && [ -f "$shared.mir" ] && [ "$(cat "$shared.label")" = "$1" ]; then
    echo "$shared"
  else
    echo "$2/${1#*:}"
  fi
}

# Lists the options that a crate is compiled with, one a line.
options_of() {
  local name word words
  name=$(name_of "$1")
  for word in $(attribute "$1" crate_edition); do printf '%s\n' --edition "$name/$word"; done
  for word in $(attribute "$1" crate_features); do printf '%s\n' --feature "$name/$word"; done
  [ "$(attribute "$1" debug_assertions)" != False ] || printf '%s\n' --no-debug-assertions "$name"
  # Its first word says that it is a dict.
  mapfile -t words < <(attribute "$1" crate_env)
  for ((word = 1; word < ${#words[@]}; word += 2)); do
    printf '%s\n' --env "$name/${words[word]}=${words[word + 1]}"
  done
}

# compile_crates COMPILER FOLDER STEP LABEL..: writes each crate's interfaces, and this step's output.
compile_crates() {
  local label stem below job root options jobs=()
  for label in "${@:4}"; do
    stem=$(stem_of "$label" "$2")
    [ "${stem%/*}" = "$2" ] || continue
    mapfile -t options < <(options_of "$label")
    for below in $(attribute "$label" deps); do
      below=$(stem_of "$below" "$2")
      options+=(--interface "$below.rti" --codegen-interface "$below.rtc")
    done
    root=$(root_of "$label")
    compile_crate "$1" "$3" "$(name_of "$label")" "$stem" "$root"
    echo "$label" > "$stem.label"
  done
  for job in "${jobs[@]}"; do wait "$job"; done
}

# compile_crate COMPILER STEP NAME STEM ROOT: the step itself runs beside the next crates, whose interfaces
# don't need its output. It adds to the caller's `jobs`, and takes its `options`.
compile_crate() {
  step "$1" interface "$3" "$4.rti" --codegen-output "$4.rtc" "${options[@]}" "$5"
  [ "$2" != object ] || options+=(--baseline)
  if [ ${#jobs[@]} -ge "$most_jobs" ]; then
    wait "${jobs[0]}"
    jobs=("${jobs[@]:1}")
  fi
  step "$1" "$2" "$3" "$4.$2" "${options[@]}" "$5" &
  jobs+=($!)
}

setup() {
  local given labels folder=${compiler%/*}
  given=$(absolute "$1")
  read_crates compiler/cli/wasm:wasm_compiler
  rm -rf "$folder" "$libraries"
  mkdir -p "$folder" "$libraries"
  compile_crates "$given" "$folder" object "${labels[@]}"
  step "$given" link wasm_compiler "$compiler" --unproved "$folder"/*.object
  chmod +x "$compiler"

  local it roots=()
  for it in "${standard[@]}" library/wasi; do roots+=("$it:${it##*/}"); done
  read_crates "${roots[@]}"
  compile_crates "$compiler" "$libraries" mir "${labels[@]}"
}

# program LABEL OUTPUT OPTION..: the crates that setup hasn't built go to a folder of their own.
program() {
  local label labels size stems=() stack=()
  read_crates "$1"
  # Zero is Bazel's sentinel for the compiler default. The command line wins.
  size=$(attribute "${labels[-1]}" stack_size)
  if [ -n "$size" ] && [ "$size" != 0 ]; then
    stack=(--stack-size "$size")
    for label in "${@:3}"; do
      if [ "$label" = --stack-size ]; then stack=(); break; fi
    done
  fi
  compile_crates "$compiler" "$scratch" mir "${labels[@]}"
  for label in "${labels[@]}"; do
    [ "$label" = library/wasi:wasi ] || stems+=("$(stem_of "$label" "$scratch").mir")
  done
  stems+=("$libraries/wasi.mir")
  write_module "$(name_of "${labels[-1]}")" "$2" "${stack[@]}" "${@:3}" "${stems[@]}"
}

# source_file SOURCE OUTPUT OPTION..
source_file() {
  local name=${1##*/} it options=() jobs=()
  name=${name%.*}
  name=${name//[^A-Za-z0-9_]/_}
  for it in core std; do
    options+=(--interface "$libraries/$it.rti" --codegen-interface "$libraries/$it.rtc")
  done
  compile_crate "$compiler" mir "$name" "$scratch/$name" "$1"
  wait "${jobs[0]}"
  write_module "$name" "$2" "${@:3}" "$libraries"/*.mir "$scratch/$name.mir"
}

# write_module NAME OUTPUT WORD..
write_module() {
  local mode=wasm candidate=$2 project=()
  if [ -n "$verification" ]; then
    candidate=$scratch/candidate.wasm
    if (( ${#replay[@]} )); then
      project=(--project-mir main)
    else
      mode=wasm-witness
    fi
  fi
  # The bootstrap link step only produces a candidate. In verification mode
  # both it and the projection stay private until AnTT accepts the exact bytes.
  step "$compiler" "$mode" "$1" "$candidate" --unproved "${project[@]}" "${@:3}" > "$scratch/witness"
  if [ -n "$verification" ]; then
    python3 -B compiler/cli/wasm/verify.py "$verification" "$1" "$candidate" "$2" "${@:3}" -- "${replay[@]}"
  else
    cat "$scratch/witness"
  fi
}

[ $# -ge 2 ] || fail "usage: ./wasm.sh setup COMPILER | ./wasm.sh runtime library/wasi | ./wasm.sh [verify-mir|recheck-mir|verify-write-all|recheck-write-all] SOURCE.rt|FOLDER:NAME OUTPUT.wasm [OPTION]..."
verification=
replay=()
if [[ $1 = verify-mir || $1 = recheck-mir || $1 = verify-write-all || $1 = recheck-write-all ]]; then
  verification=$1
  shift
  usage="./wasm.sh $verification SOURCE.rt|FOLDER:NAME OUTPUT.wasm [--stack-size BYTES]"
  if [[ $verification = *-mir ]]; then
    usage+=" [--expect BYTE [--summarize | [--growth-bytes BYTES [--growth-budget mir|wasm]] [--refused-map BYTES ...]]"
    usage+=" | --overflow [--summarize] | --cycle PREFIX PERIOD] [--fuel STEPS]"
    usage+=" [--check-unit] [--link-units] [--prove-total BYTE]"
  fi
  (( $# >= 2 )) || fail "usage: $usage"
  paths=("$1" "$2")
  shift 2
  stack_option=()
  while (( $# )); do
    if [[ $1 = --stack-size && $# -ge 2 && ${#stack_option[@]} = 0 ]]; then
      stack_option=("$1" "$2")
      shift 2
    elif [[ $verification = *-mir && $1 != --stack-size ]]; then
      replay+=("$1")
      shift
    else
      fail "usage: $usage"
    fi
  done
  set -- "${paths[@]}" "${stack_option[@]}"
  case $1 in setup|runtime) fail "expected a source file or target" ;; esac
  [ -f compiler/cli/wasm/verify.py ] || fail "MIR verification requires a source checkout"
fi
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
if [ "$1" = setup ]; then
  setup "$2"
  exit
fi
[ -x "$compiler" ] || fail "there is no $compiler yet, so run ./wasm.sh setup first"
if [ "$1" = runtime ]; then
  [ "$2" = library/wasi ] || fail "expected ./wasm.sh runtime library/wasi"
  read_crates library/wasi:wasi
  compile_crates "$compiler" "$libraries" mir library/wasi:wasi
  exit
fi
output=$(absolute "$2")
case $1 in
*:*) program "$1" "$output" "${@:3}" ;;
*) source_file "$(absolute "$1")" "$output" "${@:3}" ;;
esac
