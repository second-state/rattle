#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Compiles the two Rattle programs of this example to the modules in wasm/, which `cargo build` puts into the
# server. It needs Docker, and builds the image of ../wasmedge/Dockerfile once. Run it after a change to
# handlers/api.rs or to ../wasi_calc/src/main.rt.

set -euo pipefail
cd "$(dirname "$0")/.."

docker build --quiet --platform linux/amd64 --tag rattle-wasm-sdk wasmedge > /dev/null
sdk=(docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" --volume "$PWD:/src")
"${sdk[@]}" rattle-wasm-sdk axum_host/handlers/api.rs axum_host/wasm/api.wasm
"${sdk[@]}" rattle-wasm-sdk wasi_calc/src/main.rt axum_host/wasm/wasi_calc.wasm
for module in api wasi_calc; do
  "${sdk[@]}" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 "axum_host/wasm/$module.wasm" > /dev/null
done
ls -l axum_host/wasm
