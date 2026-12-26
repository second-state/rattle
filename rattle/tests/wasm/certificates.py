# SPDX-License-Identifier: Apache-2.0
"""Exercise the public verification path and require real kernel failures for changed bytes."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "build/wasm/proofs"
TOTAL = "tests/prover/claims/total:total"
ROWS = "tests/prover/claims/rows:rows"


def build(mode, source, output, *options, error=None, **env):
    result = subprocess.run(["./wasm.sh", mode, source, output, *options], cwd=ROOT,
                            env={**os.environ, **env}, text=True, capture_output=True, timeout=120)
    log = result.stdout + result.stderr
    if (error is None and result.returncode) or (error and (not result.returncode or error not in log)):
        raise SystemExit(f"{mode} {source}: expected {error or 'success'}, got {result.returncode}\n{log}")


def exercise(folder):
    module = folder / "checked.wasm"
    evidence = folder / "checked.wasm.proof.json"
    edge = folder / "edge.rt"
    edge.write_text("fn main() -> u8 { 255 }\n")
    for source, code, options in [(edge, 255, ["--stack-size", "1"]),
                                  (ROWS, 0, ["--stack-size", "16"]), (TOTAL, 3, [])]:
        build("verify-mir", source, module, *options)
        build("recheck-mir", source, module, *options)
        body = module.read_bytes()
        ordinary = folder / "ordinary.wasm"
        subprocess.run(["./wasm.sh", source, ordinary, *options], cwd=ROOT, check=True, timeout=120)
        if body != ordinary.read_bytes():
            raise SystemExit("constant certificate does not cover ordinary codegen")
        report = json.loads(evidence.read_bytes())
        if (report["wasm_sha256"] != hashlib.sha256(body).hexdigest()
                or report["exit_status"] != code or report["antt"] != "accepted"
                or report["stack"] != (16 if options else 8388608)
                or report["source_contracts_checked"] or "proof : Refines" not in report["certificate"]
                or not any(item["file"] == "wasi.mir" for item in report["mir"])):
            raise SystemExit(f"bad proof report for {source}")
        result = subprocess.run([os.environ.get("WASMEDGE", "wasmedge"), module],
                                capture_output=True, timeout=30)
        if result.returncode != code or result.stdout or result.stderr:
            raise SystemExit(f"unexpected WasmEdge result for {source}: {result}")
        (REPORTS / f"exit-{code}.proof.json").write_bytes(evidence.read_bytes())
        if source == edge:
            edge.write_text("fn main() -> u8 { 254 }\n")
            build("recheck-mir", source, module, *options, error="bytes ≡ binary")
            # A different requested size with identical rounded bounds still
            # has to match the saved build options.
            edge.write_text("fn main() -> u8 { 255 }\n")
            build("recheck-mir", source, module, "--stack-size", "16", error="proof report differs")

    original = evidence.read_bytes()
    # These are mutations of the real module, including a type-correct
    # replacement for the guard's unreachable and a different return value.
    for before, after in [
        (b"\x41\x03\x0f", b"\x41\x04\x0f"),
        (b"\x04\x40\x00\x0b", b"\x04\x40\x01\x0b"),
        (b"\x10\x01\x10\x02", b"\x10\x02\x10\x01"),
        (b"proc_exit", b"proc_exiT"),
    ]:
        if before not in body:
            raise SystemExit(f"missing test pattern {before!r}")
        module.write_bytes(body.replace(before, after, 1))
        build("recheck-mir", TOTAL, module, error="bytes ≡ binary")
    module.write_bytes(body + b"\x00")
    build("recheck-mir", TOTAL, module, error="bytes ≡ binary")
    module.write_bytes(body)
    evidence.write_bytes(original.replace(b"proof : Refines", b"bad : Refines"))
    build("recheck-mir", TOTAL, module, error="proof report differs")
    evidence.write_bytes(original)

    build("verify-mir", TOTAL, module, "--stack-size", "0", error="16-byte finish frame")
    build("verify-mir", TOTAL, module, error="no-antt", ANTT=str(folder / "no-antt"))
    build("verify-mir", TOTAL, module, error="MIR verification failed", ANTT="/bin/true")
    build("verify-mir", "tests/programs/hello:hello", module, error="unsupported MIR")
    if module.read_bytes() != body or evidence.read_bytes() != original:
        raise SystemExit("a failed verification changed a previously accepted artifact")
    print("MIR certificates checked for 0, 3 and 255. Changed bytes and missing evidence rejected.")


if __name__ == "__main__":
    REPORTS.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as work:
        exercise(Path(work))
