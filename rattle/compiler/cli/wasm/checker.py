# SPDX-License-Identifier: Apache-2.0
"""Run the AnTT kernel on a project from source and require an unconditional verdict."""

import json
import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[3]
THEORY = ROOT / "compiler/backend/wasm/refinement"
REFINEMENT = {"RattleWasm", "RattleWasm.Mir", "RattleWasm.Module", "RattleWasm.Execution"}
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


def project(folder, text):
    """Check a concrete proof in a fresh project that imports this checkout's theory."""
    config = json.loads((THEORY / "antt-project.json").read_text())
    mounts = {name: str((THEORY / path).resolve()) for name, path in config["mounts"].items()}
    mounts[config["name"]] = str(THEORY)
    config.update(name="WasmCertificate", mounts=mounts)
    (folder / "antt-project.json").write_text(json.dumps(config))
    source = folder / "src"
    source.mkdir()
    (source / "Lib.antt").write_text(text)
    return source
