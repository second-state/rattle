#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Runs a command in a container for x86-64 Linux, in this checkout's rattle/. Rattle's compiler runs only
# there, so this is how to build and test on another machine, such as a Mac. The modules that the compiler
# writes run on any machine that has WasmEdge.
#
#   tests/wasm/container/run.sh [COMMAND [ARGUMENT]..]
#
# With no command, it starts a shell. It needs Docker. The image has Rust for the bootstrap, Bazel, Python and
# WasmEdge. The checkout is mounted, so `build/` stays. Bazel and Cargo share a cache volume per user.
# PUBLISH is a port of the container to reach from outside, for a server.

set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../../.." && pwd)
uid=$(id -u)
gid=$(id -g)
# Rootless Docker maps container root to the caller on the host.
security=$(docker info --format '{{json .SecurityOptions}}')
if [[ $security == *name=rootless* ]]; then uid=0 gid=0; fi
image=rattle-wasm:$uid-$gid

docker build --quiet --platform linux/amd64 --tag "$image" \
  --build-arg "USER_ID=$uid" --build-arg "GROUP_ID=$gid" "$here" > /dev/null

options=(--rm --interactive --platform linux/amd64 --volume "$root:/work"
  --volume "rattle-cache-$uid-$gid:/home/rattle/.cache" --workdir /work/rattle)
[ ! -t 0 ] || options+=(--tty)
[ -z "${PUBLISH:-}" ] || options+=(--publish "$PUBLISH:$PUBLISH")
[ $# -gt 0 ] || set -- bash
exec docker run "${options[@]}" "$image" "$@"
