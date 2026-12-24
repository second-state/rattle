#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# The Python suites take a single executable as their runner. Keep JIT
# compilation logs out of the guest's stdout and forward signals to the VM.
set -eu
exec "${WASMEDGE:-wasmedge}" --log-level error --run-mode "$WASMEDGE_MODE" "$@"
