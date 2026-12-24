# SPDX-License-Identifier: Apache-2.0
"""Check the literal write certificate, its rejection cases and the real host."""

import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile

from certificates import REPORTS, ROOT, build
from finish import ENGINE, run_modes
from imports import module_imports


SOURCE = "examples/verified_hello.rt"
GREETING = b"Hello, World!\n"


def error_table():
    # Keep the observation model in sync with files.rt's special case for
    # ENOTCAPABLE and the other 75 entries of the WASI to Linux mapping.
    wasi = ROOT / "library/wasi/src"
    host = ROOT / "compiler/backend/wasm/refinement/hello/src/Host.antt"
    numbers = (wasi / "errors.rt").read_text().split("static NUMBERS:", 1)[1]
    codes = numbers.split("= [", 1)[1].split("]", 1)[0]
    expected = list(map(int, re.findall(r"\d+", codes)))
    model = host.read_text().split("errors = [", 1)[1].split("]", 1)[0]
    if (len(expected) != 77 or expected[0] != 0
            or list(map(int, re.findall(r"\d+", model))) != expected[1:76] + [9]):
        raise SystemExit("check the WASI errno projection in Host.antt")


def run(module, expected):
    for mode, result in run_modes(module):
        if result.returncode or result.stdout != expected or result.stderr:
            raise SystemExit(f"unexpected result for {module} in {mode}: {result}")


def write_call(literal, fd=1):
    return f'let _ = std::os::linux::write({fd}, b"{literal}"); '


def check(folder):
    module = folder / "verified_hello.wasm"
    evidence = folder / "verified_hello.wasm.proof.json"
    build("verify-mir", SOURCE, module)
    build("recheck-mir", SOURCE, module)
    body = module.read_bytes()
    original = evidence.read_bytes()
    report = json.loads(original)
    if (report["scope"] != "literal-write-v1" or report["entry"] != "verified_hello::main"
            or report["wasm_sha256"] != hashlib.sha256(body).hexdigest()
            or report["request"] != {"import": "fd_write", "descriptor": 1, "calls": 1,
                                     "bytes": list(GREETING)}
            or report["exit_status"] != 0 or report["source_contracts_checked"]
            or report["antt"] != "accepted" or "proof : Refines" not in report["certificate"]
            or module_imports(module, "wasi_snapshot_preview1") != {"fd_write"}):
        raise SystemExit("unexpected Hello World certificate or imports")
    run(module, GREETING)
    if Path("/dev/full").exists():
        with open("/dev/full", "wb") as full:
            subprocess.run([ENGINE, "--log-level", "error", module], stdout=full,
                           check=True, timeout=30)

    ordinary = folder / "ordinary.wasm"
    subprocess.run(["./wasm.sh", SOURCE, ordinary], cwd=ROOT, check=True, timeout=120)
    run(ordinary, GREETING)

    # Recheck the file itself, even when the previous report still claims success.
    pointer = report["stack"] + 1024 + 16
    vector = struct.pack("<II", pointer, len(GREETING))
    for before, after in [
        (b"fd_write", b"fd_read_"),
        (b"\x41\x01\x41", b"\x41\x02\x41"),  # stdout -> stderr
        (b"\x41\x88\x88\x80\x04\x10", b"\x41\x80\x88\x80\x04\x10"),  # count overlaps vector
        (vector, struct.pack("<II", pointer + 1, len(GREETING))),
        (vector, struct.pack("<II", pointer, len(GREETING) - 1)),
        (GREETING, GREETING.upper()),
    ]:
        if before not in body:
            raise SystemExit(f"missing test pattern {before!r}")
        module.write_bytes(body.replace(before, after, 1))
        build("recheck-mir", SOURCE, module, error="bytes ≡ binary")
    module.write_bytes(body)

    source = folder / "verified_hello.rt"
    source.write_text((ROOT / SOURCE).read_text().replace("World!", "Earth!"))
    build("recheck-mir", source, module, error="bytes ≡ binary")
    evidence.write_bytes(original.replace(b'"descriptor": 1', b'"descriptor": 2'))
    build("recheck-mir", SOURCE, module, error="proof report differs")
    evidence.write_bytes(original)

    call = write_call("x")
    for statements in (call * 2 + "0", write_call("x", fd=2) + "0", call + "1",
                       write_call("") + "0", write_call("x" * 65) + "0"):
        source.write_text("fn main() -> u8 { " + statements + " }\n")
        build("verify-mir", source, module, error="unsupported MIR")
    build("verify-mir", SOURCE, module, error="no-antt", ANTT=str(folder / "no-antt"))
    if module.read_bytes() != body or evidence.read_bytes() != original:
        raise SystemExit("failed verification changed a previously accepted artifact")

    # Exercise both length limits and an active data segment spanning two pages.
    for payload, stack in ((b"\xff", 16), (bytes(range(64)), 64480)):
        literal = "".join(f"\\x{byte:02x}" for byte in payload)
        source.write_text('fn main() -> u8 { ' + write_call(literal) + '0 }\n')
        other = folder / "other.wasm"
        build("verify-mir", source, other, "--stack-size", str(stack))
        run(other, payload)

    REPORTS.mkdir(exist_ok=True, parents=True)
    (REPORTS / module.name).write_bytes(body)
    (REPORTS / evidence.name).write_bytes(original)
    print("Hello World checked in all three modes. Changed modules, MIR and reports rejected.")


if __name__ == "__main__":
    error_table()
    with tempfile.TemporaryDirectory() as work:
        check(Path(work))
