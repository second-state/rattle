#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles each Rattle handler to a module of its own: handlers/NAME/src/main.rt to NAME.wasm, which
# `cargo build` puts into the server. It needs Docker, and builds the image of ../wasmedge/Dockerfile once.
#
# This compiles and checks no proof. `bazel build //examples/axum_host/handlers/...` is what checks them.

set -euo pipefail
cd "$(dirname "$0")"

docker build --quiet --platform linux/amd64 --tag rattle-wasm-sdk ../wasmedge > /dev/null
sdk=(docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" --volume "$PWD:/src")
for name in fib upper reverse lines; do
  "${sdk[@]}" rattle-wasm-sdk "handlers/$name/src/main.rt" "$name.wasm"
  "${sdk[@]}" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 "$name.wasm" > /dev/null
done
ls -l ./*.wasm
