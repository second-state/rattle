# SPDX-License-Identifier: Apache-2.0

# What it takes to build Rattle and to run the WebAssembly tests, on x86-64 Linux. See run.sh.
FROM debian:trixie AS checks

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates git gawk bash coreutils findutils sed grep diffutils python3 wabt shellcheck \
    && rm -rf /var/lib/apt/lists/*

# Check imports and the runner without installing either compiler.
RUN curl -fsSL https://github.com/WasmEdge/WasmEdge/releases/download/0.19.0/WasmEdge-0.19.0-manylinux_2_28_x86_64.tar.gz -o /tmp/wasmedge.tar.gz \
    && echo '975db8d1f126d3f86c3bcea793c497db47197b5d0f8ac8d451e9a085923ab9ee  /tmp/wasmedge.tar.gz' | sha256sum -c - \
    && mkdir -p /opt/wasmedge && tar -xzf /tmp/wasmedge.tar.gz -C /opt/wasmedge && rm /tmp/wasmedge.tar.gz
ENV PATH=/opt/wasmedge/bin:$PATH LD_LIBRARY_PATH=/opt/wasmedge/lib64:/opt/wasmedge/lib
ENV WASMEDGE_SDK=/opt/wasmedge

# Exercise the exact modules through the WasmEdge C API with scripted replies.
FROM checks AS integration
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*

FROM checks AS compiler
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential xz-utils file procps time binutils && rm -rf /var/lib/apt/lists/*

# The bootstrap's first compiler is built with Rust.
ENV RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain nightly-2026-08-15 \
    && rustup target add x86_64-unknown-linux-musl && rustup component add clippy rustfmt

# Bazel, by way of Bazelisk, which reads .bazelversion. It checks the proofs.
RUN curl -fsSL -o /usr/local/bin/bazel https://github.com/bazelbuild/bazelisk/releases/download/v1.25.0/bazelisk-linux-amd64 \
    && chmod +x /usr/local/bin/bazel

# Seed new cache volumes with directories owned by the user who writes the bind mount.
ARG USER_ID=1000
ARG GROUP_ID=1000
ENV HOME=/home/rattle XDG_CACHE_HOME=/home/rattle/.cache CARGO_HOME=/home/rattle/.cache/cargo
RUN mkdir -p "$CARGO_HOME" "$XDG_CACHE_HOME/bazel" \
    && chown -R "$USER_ID:$GROUP_ID" "$HOME"
USER ${USER_ID}:${GROUP_ID}
