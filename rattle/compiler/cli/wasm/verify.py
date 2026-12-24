# SPDX-License-Identifier: Apache-2.0
"""Certify a constant MIR entry against the complete bytes of one WebAssembly module."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile

from checker import REFINEMENT, check, project


def numbers(data):
    return "[ " + ", ".join(map(str, data)) + " ]"


def certificate(module, crate, stack, code):
    # Only decimal numerals enter the trusted template. Recreate it from
    # fresh MIR even when rechecking an existing module and report.
    return f"""from RattleWasm use Refines, certify
from RattleWasm.Module use Bytes
from RattleTrees.Proofs.Tree use pure-bind
from std.List use [], ◌∷◌
from std.Path use refl

abbrev bytes : Bytes
bytes = {numbers(module)}

abbrev crate : Bytes
crate = {numbers(crate.encode())}

proof : Refines bytes crate {stack} {code}
proof = certify bytes crate {stack} {code} omega omega omega refl (simp pure-bind) refl
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def verify(mode, crate, candidate, output, *inputs):
    if mode not in ("verify-mir", "recheck-mir"):
        raise ValueError("unknown verification mode")
    work = candidate.parent
    kind, code, requested, depth = (work / "witness").read_text().split()
    code, requested = int(code), int(requested)
    if kind != "constant-u8-v1" or not 0 <= code <= 255 or depth != "128":
        raise ValueError("unsupported MIR witness or type depth")
    stack = (requested + 15) // 16 * 16
    if not 16 <= stack <= 2**30 - 1024:
        raise ValueError("MIR verification requires room for the 16-byte finish frame")
    if inputs[:1] == ("--stack-size",):
        inputs = inputs[2:]
    if not inputs or not all(path.endswith(".mir") for path in inputs):
        raise ValueError("expected the compiler's MIR input list")

    recheck = mode == "recheck-mir"
    evidence = output.with_name(output.name + ".proof.json")
    path = output if recheck else candidate
    # Bound rechecking costs even if the supplied file isn't a candidate.
    if path.stat().st_size > 512 or len(crate.encode()) > 128:
        raise ValueError("outside the constant-entry certificate size limit")
    module = path.read_bytes()
    text = certificate(module, crate, stack, code)
    verdict = check(project(work, text), REFINEMENT | {"WasmCertificate"})
    report = {
        "scope": kind,
        "entry": crate + "::main",
        "mir_target": "x86_64-linux",
        "module_target": "wasm32-wasip1",
        "exit_status": code,
        "requested_stack": requested,
        "stack": stack,
        "max_type_depth": int(depth),
        "wasm_sha256": digest(module),
        "mir": [{"file": Path(name).name, "sha256": digest(Path(name).read_bytes())}
                for name in inputs],
        "antt": verdict["verdict"],
        "certificate": text,
        "source_contracts_checked": False,
        "assumptions": ["trusted frontend, MIR projection and proof driver", "Wasm fragment semantics",
                        "successful instantiation", "WASI proc_exit and normal _start return"],
    }
    encoded = json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if recheck:
        if module != candidate.read_bytes() or evidence.read_text() != encoded:
            raise ValueError("module or proof report differs from the fresh build")
    else:
        # Stage in the destination directory. Publish the exact checked buffer
        # last, so a failed proof never truncates an earlier build.
        if output.is_dir():
            raise ValueError(f"{output} is a directory")
        with tempfile.TemporaryDirectory(dir=output.parent) as stage:
            wasm = Path(stage) / "module"
            proof = Path(stage) / "report"
            wasm.write_bytes(module)
            proof.write_text(encoded)
            proof.replace(evidence)
            wasm.replace(output)
    print(f"AnTT accepted {crate}::main -> exit {code} (constant MIR, {len(module)} Wasm bytes).")
    print(f"Proof report: {evidence}")


if __name__ == "__main__":
    try:
        verify(sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]), *sys.argv[5:])
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"MIR verification failed: {error}")
