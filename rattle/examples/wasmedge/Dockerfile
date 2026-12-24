# SPDX-License-Identifier: Apache-2.0

# The prebuilt Rattle compiler for WebAssembly, with WasmEdge to check and run what it writes. The compiler
# runs on x86-64 Linux with AVX2 only, so build and run this image with `--platform linux/amd64`. Docker
# emulates that on another machine, such as a Mac with Apple silicon.
#
#   docker build --platform linux/amd64 -t rattle-wasm-sdk rattle/examples/wasmedge
#   docker run --rm --platform linux/amd64 -v "$PWD:/src" rattle-wasm-sdk hello.rt hello.wasm
#   docker run --rm --platform linux/amd64 -v "$PWD:/src" --entrypoint wasmedge rattle-wasm-sdk validate --wasm-2 hello.wasm
#
# The compiler skips proofs. See ../WASM.md for what checks them.
FROM debian:trixie-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    bash ca-certificates coreutils curl gawk python3 \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL https://github.com/second-state/rattle/releases/download/wasmedge-sdk-v1/rattle-wasm-linux-x86_64.tar.gz -o /tmp/sdk.tar.gz \
    && echo '3f2a1dc8202ad69534a1979b0936d362f6f5dd7fb21a24c52bb276882829819d  /tmp/sdk.tar.gz' | sha256sum -c - \
    && mkdir -p /opt/rattle && tar -xzf /tmp/sdk.tar.gz -C /opt/rattle --strip-components 1 && rm /tmp/sdk.tar.gz

RUN curl -fsSL https://github.com/WasmEdge/WasmEdge/releases/download/0.19.0/WasmEdge-0.19.0-manylinux_2_28_x86_64.tar.gz -o /tmp/wasmedge.tar.gz \
    && echo '975db8d1f126d3f86c3bcea793c497db47197b5d0f8ac8d451e9a085923ab9ee  /tmp/wasmedge.tar.gz' | sha256sum -c - \
    && mkdir -p /opt/wasmedge && tar -xzf /tmp/wasmedge.tar.gz -C /opt/wasmedge && rm /tmp/wasmedge.tar.gz
ENV PATH=/opt/wasmedge/bin:$PATH LD_LIBRARY_PATH=/opt/wasmedge/lib64:/opt/wasmedge/lib

# Paths on the command line count from here, so mount your sources at /src.
WORKDIR /src
ENTRYPOINT ["/opt/rattle/wasm.sh"]
