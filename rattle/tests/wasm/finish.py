# SPDX-License-Identifier: Apache-2.0
"""Exercise the assumptions of the AnTT exit model against real emitted modules."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from imports import module_imports


ROOT = Path(__file__).resolve().parents[2]
ENGINE = os.environ.get("WASMEDGE", "wasmedge")


def build_host(folder, name):
    """Build a WasmEdge test host in CI or with a local SDK."""
    sdk = os.environ.get("WASMEDGE_SDK")
    root = Path(sdk) if sdk else Path(shutil.which(ENGINE)).resolve().parents[1]
    if not sdk and (not (root / "include/wasmedge/wasmedge.h").exists() or not shutil.which("cc")):
        print(f"Set WASMEDGE_SDK and install cc for the {name} checks.")
        return None
    host = folder / name
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Werror", "-I", root / "include",
                    ROOT / f"tests/wasm/{name}.c", "-L", root / "lib64", "-L", root / "lib",
                    "-lwasmedge", "-o", host], check=True)
    return host


def mode_commands(module):
    subprocess.run([ENGINE, "validate", "--wasm-2", module], check=True)
    for mode in ("interpreter", "jit", "aot"):
        target = module
        if mode == "aot":
            target = module.with_suffix(".aot.wasm")
            subprocess.run([ENGINE, "compile", "--wasm-2", "--log-level", "error", module, target],
                           check=True, timeout=60)
        yield mode, [ENGINE, "--log-level", "error", "--run-mode", mode, target]


def run_modes(module):
    for mode, command in mode_commands(module):
        yield mode, subprocess.run(command, capture_output=True, timeout=60)


def check(folder, name, size, status):
    module = folder / f"{name}-{size}.wasm"
    label = f"tests/prover/claims/{name}:{name}"
    subprocess.run(["./wasm.sh", label, module, "--stack-size", str(size)], cwd=ROOT, check=True)
    if module_imports(module, "wasi_snapshot_preview1") != {"proc_exit"}:
        raise SystemExit(f"{label} now needs host calls outside the exit model")
    for mode, run in run_modes(module):
        log = run.stdout + run.stderr
        expected = 134 if size == 0 else status
        expected_log = b"execution failed: unreachable" in log if size == 0 else not log
        if run.returncode != expected or not expected_log:
            raise SystemExit(f"{label} with {size} bytes in {mode} exited {run.returncode}, "
                             f"expected {expected}, output {log!r}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        for program, code in (("rows", 0), ("total", 3)):
            for stack in (0, 16):
                check(Path(work), program, stack, code)
    print("WasmEdge exit and stack boundary checks passed in all three modes.")
