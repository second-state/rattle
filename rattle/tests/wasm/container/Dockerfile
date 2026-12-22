# SPDX-License-Identifier: Apache-2.0

# What it takes to build Rattle and to run the WebAssembly tests, on x86-64 Linux. See run.sh.
FROM --platform=linux/amd64 debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl ca-certificates git gawk bash coreutils findutils sed grep diffutils \
    xz-utils file procps time python3 binutils && rm -rf /var/lib/apt/lists/*

# The bootstrap's first compiler is built with Rust.
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain nightly-2026-08-15 \
    && rustup target add x86_64-unknown-linux-musl

# Bazel, by way of Bazelisk, which reads .bazelversion. It checks the proofs.
RUN curl -fsSL -o /usr/local/bin/bazel https://github.com/bazelbuild/bazelisk/releases/download/v1.25.0/bazelisk-linux-amd64 \
    && chmod +x /usr/local/bin/bazel

# WasmEdge runs the modules.
RUN mkdir -p /opt/wasmedge && curl -fsSL https://github.com/WasmEdge/WasmEdge/releases/download/0.19.0/WasmEdge-0.19.0-manylinux_2_28_x86_64.tar.gz \
    | tar -xz -C /opt/wasmedge
ENV PATH=/opt/wasmedge/bin:$PATH LD_LIBRARY_PATH=/opt/wasmedge/lib64:/opt/wasmedge/lib
