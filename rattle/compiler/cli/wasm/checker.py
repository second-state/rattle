# SPDX-License-Identifier: Apache-2.0
"""Run the AnTT kernel on a project from source and require an unconditional verdict."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[3]
THEORY = ROOT / "compiler/backend/wasm/refinement"
MACHINE = {"RattleWasm.Module", "RattleWasm.Memory", "RattleWasm.Machine"}
SIMULATION = MACHINE | {"RattleWasm.LinearMemory", "RattleWasm.Invariant", "RattleWasm.Simulation",
                        "RattleWasm.Mir", "RattleWasm.Execution", "RattleWasm.Termination"}
SCALAR = SIMULATION | {
    "RattleWasm.Scalar", "RattleWasm.Locals", "RattleWasm.Guard", "RattleWasm.Join",
    "RattleWasm.Leaf", "RattleWasm.Call", "RattleWasm.CallSite", "RattleWasm.Loop",
    "RattleWasm.Countdown", "RattleWasm.Count", "RattleWasm.CountCall", "RattleWasm.Packed",
    "RattleWasm.Unary", "RattleWasm.Stages", "RattleWasm.Entry", "RattleWasm.Status",
    "RattleWasm.Command", "RattleWasm.File",
}
REFINEMENT = SIMULATION | {"RattleWasm"}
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


def _install(name, writer, subdir="."):
    """Publish a complete, lock-checked bootstrap input atomically on first use."""
    target = ROOT / "build" / name
    if target.is_dir():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as work:
        generated = Path(work) / name
        subprocess.run(["bash", "-eo", "pipefail", "-c", 'source bootstrap/steps.sh; "$1" "$2"',
                        "bootstrap-input", writer, generated / subdir], cwd=ROOT, check=True)
        try:
            generated.rename(target)
        except OSError:
            # Another checker may have installed the same input concurrently.
            if not target.is_dir():
                raise
    return target


def ensure_table():
    _install("call-table", "write_call_table", "src")


def ensure_native():
    """The native code_of specification also imports the x86 and Linux models."""
    ensure_table()
    model = _install("x86-model", "write_model")
    # A previous bootstrap may have left an older model in the shared build tree.
    lock = ROOT / "compiler/backend/refinement/model/source/model.lock"
    for row in lock.read_text().splitlines():
        digest, source = row.split()
        library, _, _, module = source.split("/", 3)
        path = model / library / module
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"{path} differs from {lock}, run bootstrap/mounts/generate.sh")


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
