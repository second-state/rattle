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
REFINEMENT = {"RattleWasm", "RattleWasm.Mir", "RattleWasm.Module", "RattleWasm.Execution"}
WRITE = {"RattleWasmWrite", "RattleLinux.SystemCalls"}
HELLO = WRITE | {"RattleWasm.Module", "RattleWasmHello", "RattleWasmHello.Input",
                 "RattleWasmHello.Program", "RattleWasmHello.Calls", "RattleWasmHello.Machine",
                 "RattleWasmHello.Behavior", "RattleWasmHello.Host", "RattleWasmHello.Wasm",
                 "RattleWasmHello.Verify"}
ANTT = os.environ.get("ANTT") or str(ROOT / "build/cargo/release/antt")


def check(source, required, output=None):
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.unlink(missing_ok=True)
    result = subprocess.run([ANTT, "report", "--no-cache", source], stdout=subprocess.PIPE)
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


def hello_project(folder, inputs, certificate):
    """Re-elaborate the entire single-write proof for this concrete MIR and file."""
    ensure_table()
    theory = THEORY / "hello"
    (folder / "antt-project.json").write_text(json.dumps(rebased(theory)))
    source = folder / "src"
    shutil.copytree(theory / "src", source)
    (source / "Input.antt").write_text(inputs)
    (source / "Certificate.antt").write_text(certificate)
    with (source / "Lib.antt").open("a") as root:
        root.write("\npub mod Certificate\n")
    return source
