# SPDX-License-Identifier: Apache-2.0
"""Exercise the CLI's compiler reference checks and verify the exact diagnostic on refusal."""

import json
import subprocess

from checker import ANTT
from mir_reference import IMPORTS, REFERENCE, UNFOLDING, alignment, literal, prepare


def expect_failure(theory, lemma, *dependent, diagnostic="TypeMismatch", branches=None):
    """Require the exact rejection and the resulting chain of skipped proofs."""
    result = subprocess.run([ANTT, "report", "--no-cache", theory], stdout=subprocess.PIPE)
    report = json.loads(result.stdout)
    proof = next(m for m in report["modules"] if m["name"] == "WasmCertificate")
    failures = {d["name"]: (d["status"], [e["kind"] for e in d["errors"]],
                            d["depends_on_unadmitted"])
                for d in proof["declaration_reports"] if d["status"] in ("rejected", "skipped")}
    expected = {lemma: ("rejected", [diagnostic], [])}
    for parent, child in zip((lemma, *dependent), dependent):
        expected[child] = ("skipped", ["DependsOnUnadmitted"], [parent])
    for child, parent in (branches or {}).items():
        expected[child] = ("skipped", ["DependsOnUnadmitted"], [parent])
    if (result.returncode != 1 or report["verdict"] != "rejected:user"
            or report["sums"]["not_admitted"] != len(expected) or failures != expected):
        raise SystemExit(f"expected {expected}, got {failures}")
