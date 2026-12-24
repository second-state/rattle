# SPDX-License-Identifier: Apache-2.0
"""Check descriptor write_all certificates, retries, failures and exact bytes."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from certificates import REPORTS, ROOT, build
from finish import ENGINE
from hello import GREETING, run
from imports import module_imports


SOURCE = "examples/verified_write_all.rt"
VERIFY = "verify-write-all"
RECHECK = "recheck-write-all"


def replies(folder, module, ordinary):
    # The CI image supplies both the headers and libwasmedge. Allow a
    # runtime-only local installation to run the remaining checks.
    sdk = os.environ.get("WASMEDGE_SDK")
    root = Path(sdk) if sdk else Path(shutil.which(ENGINE)).resolve().parents[1]
    if not sdk and (not (root / "include/wasmedge/wasmedge.h").exists() or not shutil.which("cc")):
        print("Set WASMEDGE_SDK and install cc for the scripted host checks.")
        return
    host = folder / "write_all_host"
    subprocess.run(["cc", "-std=c11", "-O2", "-Wall", "-Werror", "-I", root / "include",
                    ROOT / "tests/wasm/write_all_host.c", "-L", root / "lib64", "-L", root / "lib",
                    "-lwasmedge", "-o", host], check=True)
    subprocess.run([host, module, ordinary], check=True, timeout=90)


def check(folder):
    module = folder / "verified_write_all.wasm"
    evidence = folder / "verified_write_all.wasm.proof.json"
    build(VERIFY, SOURCE, module)
    build(RECHECK, SOURCE, module)
    body = module.read_bytes()
    original = evidence.read_bytes()
    report = json.loads(original)
    if (report["scope"] != "write-all-contract-v1" or report["entry"] != "verified_write_all::main"
            or report["wasm_sha256"] != hashlib.sha256(body).hexdigest()
            or report["exit_status"] != {"complete": 0, "zero_progress_or_error": 1}
            or report["request"]["bytes"] != list(GREETING) or report["request"]["descriptor"] != 1
            or report["source_contracts_checked"] or report["mir_execution_checked"]
            or report["antt"] != "accepted" or "RattleWasmWhole.Verify" not in report["certificate"]
            or module_imports(module, "wasi_snapshot_preview1") != {"fd_write", "proc_exit"}):
        raise SystemExit("unexpected write_all report or imports")

    ordinary = folder / "ordinary.wasm"
    subprocess.run(["./wasm.sh", SOURCE, ordinary], cwd=ROOT, check=True, timeout=120)
    for target in (module, ordinary):
        run(target, GREETING)
        if Path("/dev/full").exists():
            with open("/dev/full", "wb") as full:
                result = subprocess.run([ENGINE, "--log-level", "error", target], stdout=full,
                                        timeout=30)
                if result.returncode != 1:
                    raise SystemExit(f"{target} failed to report the write error")
    replies(folder, module, ordinary)

    # Type-correct changes to EINTR handling, zero progress, suffix update
    # and error status must each fail inside AnTT, before comparing reports.
    for before, after in [
        (b"\x41\x1b\x46\x0d\x00", b"\x41\x1b\x46\x0d\x01"),
        (b"\x45\x0d\x01", b"\x45\x0d\x00"),
        (b"\x6a\x22\x00", b"\x6b\x22\x00"),
        (b"\x41\x01\x10\x01\x00", b"\x41\x00\x10\x01\x00"),
        (GREETING, GREETING.upper()),
    ]:
        if body.count(before) != 1:
            raise SystemExit(f"ambiguous test pattern {before!r}")
        module.write_bytes(body.replace(before, after))
        build(RECHECK, SOURCE, module, error="bytes ≡ binary")
    module.write_bytes(body)
    evidence.write_bytes(original.replace(b'"complete": 0', b'"complete": 1'))
    build(RECHECK, SOURCE, module, error="proof report differs")
    evidence.write_bytes(original)

    source = folder / "verified_write_all.rt"
    sample = (ROOT / SOURCE).read_text()
    source.write_text(sample.replace("World!", "Earth!"))
    build(RECHECK, source, module, error="bytes ≡ binary")
    for old, new in [("Err(_) => 1", "Err(_) => 0"), ("write_all(1", "write_all(2"),
                     ("Hello, World!\\n", ""), ("Hello, World!\\n", "x" * 65)]:
        source.write_text(sample.replace(old, new))
        build(VERIFY, source, module, error="unsupported MIR")
    build(VERIFY, "examples/verified_hello.rt", module, error="matching write_all")
    build("verify-mir", SOURCE, module, error="matching write_all")
    build(VERIFY, SOURCE, module, error="no-antt", ANTT=str(folder / "no-antt"))
    if module.read_bytes() != body or evidence.read_bytes() != original:
        raise SystemExit("failed verification overwrote the accepted write_all module or report")

    for payload, stack in ((b"\xff", 1), (bytes(range(64)), 64480)):
        literal = "".join(f"\\x{byte:02x}" for byte in payload)
        source.write_text(sample.replace("Hello, World!\\n", literal))
        other = folder / "other.wasm"
        build(VERIFY, source, other, "--stack-size", str(stack))
        run(other, payload)

    REPORTS.mkdir(exist_ok=True, parents=True)
    (REPORTS / module.name).write_bytes(body)
    (REPORTS / evidence.name).write_bytes(original)
    print("write_all contract checked. Modified bytes, caller, proof and mode rejected.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        check(Path(work))
