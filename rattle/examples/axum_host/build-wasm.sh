#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles the Rattle crate in handlers/ to handlers.wasm, which exports each handler by its name and which
# `cargo build` puts into the server. It needs Docker, and builds the image of ../wasmedge/Dockerfile once.
#
# The compiler of that image is older than `--export`. So this first builds the compiler of this checkout
# with it, which takes a few minutes, once. Remove ../../build/wasm to have it built again.
#
# This compiles and checks no proof. `bazel build //examples/axum_host/handlers` is what checks them.

set -euo pipefail
cd "$(dirname "$0")/../.."

docker build --quiet --platform linux/amd64 --tag rattle-wasm-sdk examples/wasmedge > /dev/null
sdk=(docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" --volume "$PWD:/src")
if [ ! -x build/wasm/compiler/wasm_compiler ]; then
  "${sdk[@]}" --entrypoint bash rattle-wasm-sdk -ec '
    mkdir -p build
    [ -d build/compiler ] || cp -R /opt/rattle/build/compiler build/
    ./wasm.sh setup /opt/rattle/build/wasm/compiler/wasm_compiler'
fi

module=examples/axum_host/handlers.wasm
"${sdk[@]}" --entrypoint ./wasm.sh rattle-wasm-sdk examples/axum_host/handlers:handlers "$module" \
  --export fibonacci --export upper --export reversed --export count
"${sdk[@]}" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 "$module" > /dev/null
ls -l "$module"
