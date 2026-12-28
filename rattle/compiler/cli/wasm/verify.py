# SPDX-License-Identifier: Apache-2.0
"""Certify a supported MIR entry against the complete bytes of one WebAssembly module."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from checker import HELLO, REFINEMENT, WHOLE, check, project, write_project


def numbers(data):
    return "[ " + ", ".join(map(str, data)) + " ]"


def certificate(module, crate, stack, code):
    # Only decimal numerals enter the trusted template. Recreate it from
    # fresh MIR even when rechecking an existing module and report.
    return f"""from RattleWasm use Refines, certify, keeps
use RattleWasm.Constant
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

kept : Constant.Keeps {code} {stack}
kept = keeps proof refl
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_certificate(work, module, stack, payload, whole):
    library = "RattleWasmWhole" if whole else "RattleWasmHello"
    inputs = f"""from Prim.Native.Nat use ℕ
from std.List use List, [], ◌∷◌

abbrev pub text : List ℕ
text = {numbers(payload)}

abbrev pub stack : ℕ
stack = {stack}
"""
    proof = f"""from RattleWasm.Module use Bytes
from {library}.Verify use Refines, certify
from std.List use [], ◌∷◌
from std.Path use refl

abbrev bytes : Bytes
bytes = {numbers(module)}

proof : Refines bytes {numbers(payload)} {stack}
proof = certify bytes refl
"""
    source = write_project(work, inputs, proof, whole=whole)
    verdict = check(source, (WHOLE if whole else HELLO) | {library + ".Certificate"})
    if whole:
        return verdict, proof, {
            "input_module": inputs,
            "contract": "std::io::write_all (WritesOn, GivesUp)",
            "request": {"import": "fd_write", "descriptor": 1, "bytes": list(payload),
                        "retry": "remaining suffix on short write, unchanged suffix on EINTR"},
            "exit_status": {"complete": 0, "zero_progress_or_error": 1},
            "progress": "termination requires returning host calls and finitely many interruptions",
            "mir_execution_checked": False,
        }
    return verdict, proof, {
        "input_module": inputs,
        "request": {"import": "fd_write", "calls": 1, "descriptor": 1, "bytes": list(payload)},
        "reply": "return 0 even on a short write or error",
    }


def specialized(mode, crate, work, module, requested, stack):
    kind, code, size, depth, *literal = (work / "witness").read_text().split()
    code = int(code)
    payload = bytes(map(int, literal))
    constant = kind == "constant-u8-v1" and not payload and 0 <= code <= 255
    whole = kind == "write-all-contract-v1"
    if whole != mode.endswith("-write-all"):
        raise ValueError("write_all contract certificates require a matching write_all entry and mode")
    writing = (whole or kind == "literal-write-v1") and 1 <= len(payload) <= 64 and code == 0
    if not (constant or writing) or depth != "128":
        raise ValueError("unsupported MIR witness or type depth")
    if int(size) != requested:
        raise ValueError("MIR witness disagrees on the guest stack size")
    if not 16 <= stack <= 2**30 - 1024:
        raise ValueError("expected a nonzero stack with room for the 16-byte finish frame")
    if whole:
        verdict, text, details = write_certificate(work, module, stack, payload, True)
        host = ("WASI fd_write with a valid count on success, proc_exit and normal _start return. "
                "Trust the caller projection, std::io::write_all contract and Result cleanup")
    elif writing:
        verdict, text, details = write_certificate(work, module, stack, payload, False)
        host = "WASI fd_write returns an error or a count within the request, normal _start return"
    else:
        text = certificate(module, crate, stack, code)
        modules = {"WasmCertificate", "RattleWasm.Constant", "RattleWasm.Contract",
                   "RattleGuarantees.Verified", "RattleGuarantees.Typed"}
        verdict = check(project(work, text), REFINEMENT | modules, declared=True)
        if not {"proof", "kept"}.issubset(verdict["declared"]["WasmCertificate"]):
            raise ValueError("missing constant execution or projected contract proof")
        details = {"projected_contract_checked": True,
                   "projected_contract": f"total, no system calls, no panic, returns {code} on success"}
        host = "WASI proc_exit and normal _start return"
    if not whole:
        details["exit_status"] = code
    summary = "write_all contract, success 0 or failure 1" if whole else f"exit {code}"
    details["scope"] = kind
    return verdict, text, details, host, summary


def verify(mode, crate, candidate, output, *inputs, replay=()):
    if mode not in ("verify-mir", "recheck-mir", "verify-write-all", "recheck-write-all"):
        raise ValueError("unknown verification mode")
    requested = 8 * 1024 * 1024  # Default guest stack for ordinary codegen.
    if inputs[:1] == ("--stack-size",):
        requested = int(inputs[1])
        inputs = inputs[2:]
    if not inputs or not all(path.endswith(".mir") for path in inputs):
        raise ValueError("expected the compiler's MIR input list")

    recheck = mode.startswith("recheck-")
    evidence = output.with_name(output.name + ".proof.json")
    path = output if recheck else candidate
    # Bound rechecking by the fresh build for the variable-size execution proof.
    limit = candidate.stat().st_size if replay else 512
    if path.stat().st_size > limit or len(crate.encode()) > 128:
        raise ValueError("outside the MIR certificate size limit")
    stack = (requested + 15) // 16 * 16
    module = path.read_bytes()
    if replay:
        if not mode.endswith("-mir"):
            raise ValueError("execution replay requires verify-mir or recheck-mir")
        import execution

        if not 0 <= stack <= 2**30 - 1024:
            raise ValueError("outside the compiler's stack range")
        verdict, text, details, summary = execution.certify(candidate, module, stack, replay, crate, inputs)
        details["scope"] = "execution-replay-v1"
        if "memory_grow_bytes" in details:
            ceiling = "MIR" if details["growth_budget"] == "mir" else "MIR rounded to whole Wasm pages"
            host = f"Single-threaded command, growth ceiling {ceiling}, checked map refusals, WASI proc_exit"
        else:
            host = "Single-threaded pure command, WASI proc_exit and normal _start return"
    else:
        verdict, text, details, host, summary = specialized(
            mode, crate, candidate.parent, module, requested, stack)
    report = {
        **details,
        "entry": crate + "::main",
        "mir_target": "x86_64-linux",
        "module_target": "wasm32-wasip1",
        "requested_stack": requested,
        "stack": stack,
        "max_type_depth": 128,
        "wasm_sha256": digest(module),
        "mir": [{"file": Path(name).name, "sha256": digest(Path(name).read_bytes())}
                for name in inputs],
        "antt": verdict["verdict"],
        "certificate": text,
        "source_contracts_checked": False,
        "assumptions": ["trusted frontend, MIR projection and proof driver", "Wasm fragment semantics",
                        "successful instantiation", host],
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
    print(f"AnTT accepted {crate}::main -> {summary} ({report['scope']}, {len(module)} Wasm bytes).")
    print(f"Proof report: {evidence}")


if __name__ == "__main__":
    try:
        boundary = sys.argv.index("--", 5)
        verify(sys.argv[1], sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]),
               *sys.argv[5:boundary], replay=sys.argv[boundary + 1:])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"MIR verification failed: {error}")
