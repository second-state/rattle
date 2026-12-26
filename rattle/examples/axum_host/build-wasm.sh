#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles the Rattle crate in handlers/ to handlers.wasm, which exports each handler by its name and which
# `cargo build` puts into the server. It needs Docker, and builds the image of ../wasmedge/Dockerfile once.
#
# The compiler of that image is older than `--export`. So this first builds the compiler of this checkout
# with it, which takes a few minutes. Keep the cache separate from a developer's local compiler.
#
# This compiles and checks no proof. `bazel build //examples/axum_host/handlers` is what checks them.

set -euo pipefail
cd "$(dirname "$0")/../.."

docker build --quiet --platform linux/amd64 --tag rattle-wasm-sdk examples/wasmedge > /dev/null
cache=build/axum_host
mkdir -p "$cache"
sdk=(docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)"
     --volume "$PWD:/src" --volume "$PWD/$cache:/src/build")
ready=$cache/wasm/libraries/.ready
if [ ! -x "$cache/wasm/compiler/wasm_compiler" ] || [ ! -s "$cache/wasm/libraries/wasi.mir" ] ||
   [ ! -f "$ready" ] || [ -n "$(find compiler library third_party wasm.sh examples/wasmedge/Dockerfile \
      -type f -newer "$ready" -print -quit)" ]; then
  "${sdk[@]}" --entrypoint bash rattle-wasm-sdk -ec '
    cp -R /opt/rattle/build/compiler build/
    ./wasm.sh setup /opt/rattle/build/wasm/compiler/wasm_compiler
    touch build/wasm/libraries/.ready'
fi

module=examples/axum_host/handlers.wasm
"${sdk[@]}" --entrypoint ./wasm.sh rattle-wasm-sdk examples/axum_host/handlers:handlers "$module" \
  --export fibonacci --export upper --export reversed --export count
"${sdk[@]}" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 "$module" > /dev/null
ls -l "$module"
