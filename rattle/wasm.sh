#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles Rattle programs to WebAssembly modules, which WasmEdge and other hosts of WASI's first preview
# can run. No theorem covers them.
#
#   ./wasm.sh setup COMPILER           builds what the other two need, with build/rattle or an earlier stage
#   ./wasm.sh runtime library/wasi     builds only that again, after a change to it
#   ./wasm.sh SOURCE.rt OUTPUT.wasm    compiles a program that needs only the standard library
#   ./wasm.sh FOLDER:NAME OUTPUT.wasm  compiles the program that a BUILD.bazel calls so
#
# Words after these are options of the last step, such as `--stack-size BYTES`.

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

# Lists the attributes of a target, as `ATTRIBUTE VALUE..` with tabs between the words.
attributes_of() {
  awk -f compiler/cli/wasm/targets.awk "${1%:*}/BUILD.bazel" |
    awk -v name="${1#*:}" -F '\t' '!/^\t/ { on = $2 == name; next } on { print substr($0, 2) }'
}

# attribute LABEL NAME: its words, one a line.
attribute() {
  attributes_of "$1" | awk -v name="$2" -F '\t' '$1 == name { for (i = 2; i <= NF; i++) print $i }'
}

# Turns a label into FOLDER:NAME. One that starts with a colon is in this folder. An alias is what it stands for.
resolve() {
  local label text actual=
  case $2 in
  //*:*) label=${2#//} ;;
  //*) label=${2#//}:${2##*/} ;;
  :*) label=$1$2 ;;
  *:*) label=$2 ;;
  *) label=$2:${2##*/} ;;
  esac
  read -r -d '' text < "${label%:*}/BUILD.bazel" || true
  [[ $text != *$'\nalias('* ]] || actual=$(attribute "$label" actual)
  if [ "$actual" ]; then resolve "${label%:*}" "$actual"; else echo "$label"; fi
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

dependencies_of() {
  local label
  [ "$1" = library/core:core ] || echo library/core:core
  for label in $(attribute "$1" deps); do resolve "${1%:*}" "$label"; done
}

# Lists a crate and all those below it, each after its dependencies.
crates_of() (
  declare -A seen
  visit() {
    local dependency
    seen[$1]=yes
    for dependency in $(dependencies_of "$1"); do
      [ "${seen[$dependency]:-}" ] || visit "$dependency"
    done
    echo "$1"
  }
  visit "$1"
)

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
  local label stem below job options jobs=()
  for label in "${@:4}"; do
    stem=$(stem_of "$label" "$2")
    [ "${stem%/*}" = "$2" ] || continue
    mapfile -t options < <(options_of "$label")
    for below in $(dependencies_of "$label"); do
      below=$(stem_of "$below" "$2")
      options+=(--interface "$below.rti" --codegen-interface "$below.rtc")
    done
    compile_crate "$1" "$3" "$(name_of "$label")" "$stem" "$(root_of "$label")"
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
  rm -rf "$folder" "$libraries"
  mkdir -p "$folder" "$libraries"
  mapfile -t labels < <(crates_of compiler/cli/wasm:wasm_compiler)
  compile_crates "$given" "$folder" object "${labels[@]}"
  step "$given" link wasm_compiler "$compiler" --unproved "$folder"/*.object
  chmod +x "$compiler"

  mapfile -t labels < <(for it in "${standard[@]}" library/wasi; do echo "$it:${it##*/}"; done)
  compile_crates "$compiler" "$libraries" mir "${labels[@]}"
}

# Compiles the runtime again, which is enough after a change to library/wasi alone.
runtime() {
  compile_crates "$compiler" "$libraries" mir library/wasi:wasi
}

# program LABEL OUTPUT OPTION..: the crates that setup hasn't built go to a folder of their own.
program() {
  local label labels stems=()
  mapfile -t labels < <(crates_of "$1")
  compile_crates "$compiler" "$scratch" mir "${labels[@]}"
  for label in "${labels[@]}" library/wasi:wasi; do stems+=("$(stem_of "$label" "$scratch").mir"); done
  write_module "$(name_of "$1")" "$2" "${@:3}" "${stems[@]}"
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
  step "$compiler" wasm "$1" "$2" --unproved "${@:3}"
}

[ $# -ge 2 ] || fail "usage: ./wasm.sh setup COMPILER | ./wasm.sh runtime library/wasi | ./wasm.sh SOURCE.rt|FOLDER:NAME OUTPUT.wasm [OPTION]..."
if [ "$1" = setup ]; then
  setup "$2"
  exit
fi
[ -x "$compiler" ] || fail "there is no $compiler yet, so run ./wasm.sh setup first"
if [ "$1" = runtime ]; then
  runtime
  exit
fi
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
output=$(absolute "$2")
case $1 in
*:*) program "$1" "$output" "${@:3}" ;;
*) source_file "$(absolute "$1")" "$output" "${@:3}" ;;
esac
