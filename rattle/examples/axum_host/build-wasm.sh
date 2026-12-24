#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles the Rattle handlers to wasm/handlers.wasm, which `cargo build` puts into the server. It needs
# Docker, and builds the image of ../wasmedge/Dockerfile once. Run it after a change to handlers/src/main.rt.
#
# This compiles and checks no proof. `bazel build //examples/axum_host/handlers` is what checks them.

set -euo pipefail
cd "$(dirname "$0")"

docker build --quiet --platform linux/amd64 --tag rattle-wasm-sdk ../wasmedge > /dev/null
sdk=(docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" --volume "$PWD:/src")
mkdir -p wasm
"${sdk[@]}" rattle-wasm-sdk handlers/src/main.rt wasm/handlers.wasm
"${sdk[@]}" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 wasm/handlers.wasm > /dev/null
ls -l wasm/handlers.wasm
