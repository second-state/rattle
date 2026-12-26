# SPDX-License-Identifier: Apache-2.0
"""Run the AnTT kernel on a project from source and require an unconditional verdict."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[3]
THEORY = ROOT / "compiler/backend/wasm/refinement"
MACHINE = {"RattleWasm.Module", "RattleWasm.Memory", "RattleWasm.Machine"}
SCALAR = MACHINE | {"RattleWasm.Scalar", "RattleWasm.Locals", "RattleWasm.Guard", "RattleWasm.Join",
                    "RattleWasm.Leaf", "RattleWasm.Call", "RattleWasm.CallSite", "RattleWasm.Loop",
                    "RattleWasm.Simulation", "RattleWasm.Countdown", "RattleWasm.Count",
                    "RattleWasm.CountCall", "RattleWasm.Packed", "RattleWasm.Unary",
                    "RattleWasm.Stages", "RattleWasm.Entry", "RattleWasm.Status",
                    "RattleWasm.Command", "RattleWasm.File", "RattleWasm.Invariant", "RattleWasm.LinearMemory",
                    "RattleWasm.Mir", "RattleWasm.Execution", "RattleWasm.Termination"}
REFINEMENT = MACHINE | {"RattleWasm", "RattleWasm.Mir", "RattleWasm.Execution", "RattleWasm.Invariant",
                        "RattleWasm.Simulation", "RattleWasm.Termination"}
WRITE = {"RattleWasmWrite", "RattleLinux.SystemCalls"}
HELLO = WRITE | {"RattleWasm.Module", "RattleWasm.Termination", "RattleWasmHello",
                 "RattleWasmHello.Input",
                 "RattleWasmHello.Program", "RattleWasmHello.Calls", "RattleWasmHello.Machine",
                 "RattleWasmHello.Behavior", "RattleWasmHello.Host", "RattleWasmHello.Wasm",
                 "RattleWasmHello.Verify"}
WHOLE = WRITE | MACHINE | {"RattleWasmHello.Host",
                           "RattleWasmWhole", "RattleWasmWhole.Input", "RattleWasmWhole.Contract",
                           "RattleWasmWhole.Module", "RattleWasmWhole.Machine", "RattleWasmWhole.Trace",
                           "RattleWasmWhole.Verify"}
ANTT = os.environ.get("ANTT") or str(ROOT / "build/cargo/release/antt")


def check(source, required, output=None, *, declared=False):
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.unlink(missing_ok=True)
    options = ["--declared"] if declared else []
    result = subprocess.run([ANTT, "report", "--no-cache", *options, source], stdout=subprocess.PIPE)
    if output:
        output.write_bytes(result.stdout)
    if result.returncode:
        # The human-readable diagnostics are much smaller than the JSON report.
        subprocess.run([ANTT, "check", "--no-cache", source])
        raise ValueError(f"AnTT refused {source} (status {result.returncode})")
    report = json.loads(result.stdout)
    if report["exit_status"] != 0 or report["verdict"] != "accepted" or report["trust"]["assumed"]:
        raise ValueError(f"unacceptable AnTT verdict for {source}")
    checked = set()
    for module in report["modules"]:
        if (module["verdict"] != "accepted" or not module["kernel_checked"]
                or not module["elaborated_this_run"] or module["counts"]["axioms"]
                or module["counts"]["admitted_by_signature"] or module["counts"]["with_holes"]
                or module["holes"]["goals"]):
            raise ValueError(f"unverified AnTT module {module['name']}")
        checked.add(module["name"])
    if required - checked:
        raise ValueError(f"missing proof modules: {sorted(required - checked)}")
    return report


def ensure_table():
    """A clean proof runner needs only the pinned syscall table from the bootstrap."""
    table = ROOT / "build/call-table"
    if not table.exists():
        table.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=table.parent) as work:
            generated = Path(work) / "call-table"
            subprocess.run(["bash", "-ec", 'source bootstrap/steps.sh; write_call_table "$1/src"',
                            "write-table", generated], cwd=ROOT, check=True)
            try:
                generated.rename(table)
            except OSError:
                # Another checker may have installed the table concurrently.
                if not (table / "src").is_dir():
                    raise


def rebased(theory):
    config = json.loads((theory / "antt-project.json").read_text())
    config["mounts"] = {name: str((theory / path).resolve()) for name, path in config["mounts"].items()}
    return config


def project(folder, text):
    """Check a concrete proof in a fresh project that imports this checkout's theory."""
    config = rebased(THEORY)
    config["mounts"][config["name"]] = str(THEORY)
    config["name"] = "WasmCertificate"
    (folder / "antt-project.json").write_text(json.dumps(config))
    source = folder / "src"
    source.mkdir()
    (source / "Lib.antt").write_text(text)
    return source


def check_contract():
    """Keep the standalone AnTT declarations synchronized with the library contract."""
    def declarations(path):
        return "\n".join(line for line in path.read_text().splitlines()
                         if not line.lstrip().startswith("--"))

    original = declarations(ROOT / "library/std/specs/System/Io.antt")
    excerpt = declarations(THEORY / "whole/src/Contract.antt")
    parts = []
    for first, following in [("abbrev pub count_of :", "abbrev pub bytes_read :"),
                             ("abbrev pub decode :", "abbrev pub error_number :"),
                             ("pub record Writes ", "pub record Scatters ")]:
        start = original.index(first)
        parts.append(original[start:original.index(following, start)])
    if " ".join(parts).split() != excerpt[excerpt.index("abbrev pub count_of :"):].split():
        raise ValueError("the standalone write contract differs from std's IO specification")


def write_project(folder, inputs, certificate, *, whole=False):
    """Check a concrete write in a private copy of the selected theory."""
    ensure_table()
    if whole:
        check_contract()
    theory = THEORY / ("whole" if whole else "hello")
    (folder / "antt-project.json").write_text(json.dumps(rebased(theory)))
    source = folder / "src"
    shutil.copytree(theory / "src", source)
    (source / "Input.antt").write_text(inputs)
    (source / "Certificate.antt").write_text(certificate)
    with (source / "Lib.antt").open("a") as root:
        root.write("\npub mod Certificate\n")
    return source
