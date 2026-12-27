# SPDX-License-Identifier: Apache-2.0
"""Check the scalar decoder against the compiler's own AnTT specifications."""

import json
import shutil
import subprocess

from checker import ANTT, ROOT, THEORY, rebased


REFERENCE = {"RattleWasmReference", "RattleWasm.Observation", "Rattle-encoding-specs.File",
             "Rattle-mir-specs.Formats.PackedPackedFunction", "Rattle-mir-specs.Internal.Grammar",
             "Rattle-mir-specs.Internal.Sound", "Rattle-mir-specs.Items",
             "Rattle-mir-specs.Bodies", "Rattle-mir-specs.Meaning"}


def prepare(folder):
    """Stage the same specs and type declarations as the native rechecker once per run."""
    subprocess.run(["bash", "bootstrap/recheck/claim.sh", "verified", folder], cwd=ROOT, check=True)
    crates = rebased(folder / "Claim")["mounts"]
    config = rebased(THEORY)
    config["mounts"]["RattleWasm"] = str(THEORY)
    for crate in ("Rattle.mir.specs", "Rattle.encoding.specs"):
        config["mounts"][crate] = crates[crate]
    bridge = folder / "RattleWasmReference"
    shutil.copytree(THEORY / "reference/src", bridge / "src")
    config["name"] = bridge.name
    (bridge / "antt-project.json").write_text(json.dumps(config))

    config["mounts"][bridge.name] = str(bridge)
    config["name"] = "WasmCertificate"
    (folder / "antt-project.json").write_text(json.dumps(config))
    source = folder / "src"
    source.mkdir()
    return source


# The compiler keeps these definitions opaque by default. Open them only
# for the concrete table equality, leaving the general proof independent
# of the implementation of the parser.
IMPORTS = """use Rattle.encoding.specs.File
use Rattle.encoding.specs.Format
use Rattle.encoding.specs.Primitives
use Rattle.mir.specs.Internal.Parser
use Rattle.mir.specs.Internal.Shape
use Rattle.mir.specs.Internal.Shapes
use Rattle.mir.specs.Internal.Sound
use Rattle.mir.specs.Internal.Grammar
use Rattle.mir.specs.Internal.Nesting
use Rattle.mir.specs.Bodies
from RattleWasmReference use Aligned
from RattleWasm.Packed use Table
"""

UNFOLDING = """unfolding File.read_all Format.◌>>=◌ Format.return Format.fail
    Primitives.byte_string Primitives.little_endian Primitives.raw_bytes
    Sound.is_sound Shape.accepts_all Shape.list Shape.inner Shape.one_of Shape.both Shape.end Shape.u32
    Shape.u64 Shape.has_raw Shape.has_counted Shape.has_u32
    Parser.◌>>=◌ Parser.return Parser.byte Parser.take_bytes Parser.four_bytes Parser.u32 Parser.u64
    Parser.one_of Parser.counted_bytes Parser.list Parser.raw Parser.items Nesting.nested Bodies.body_of
    Shapes.function Shapes.entry Shapes.generics Shapes.term Shapes.ty Shapes.int_ty Shapes.statement
    Shapes.rvalue Shapes.operand Shapes.binary_op Shapes.mode Shapes.function_ref
    Shapes.place Shapes.projection Shapes.intrinsic
    Grammar.function Grammar.entry Grammar.generics Grammar.term Grammar.ty Grammar.int_ty Grammar.statement
    Grammar.rvalue Grammar.operand Grammar.binary_op Grammar.mode Grammar.function_ref
    Grammar.place Grammar.projection Grammar.intrinsic"""


def literal(data):
    return "[ " + ", ".join(map(str, data)) + " ]" if data else "[]"


def alignment(table):
    rows = ",\n    ".join(f"({key}, {literal(data)})" for key, data in table.items())
    proof = "(refl, " * len(table) + "tt" + ")" * len(table)
    return f"""
abbrev entries : Table
entries = [ {rows} ]

aligned : Aligned entries
{UNFOLDING}
aligned = {proof}
"""


def expect_failure(theory, lemma, *dependent, diagnostic="TypeMismatch"):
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
    if (result.returncode != 1 or report["verdict"] != "rejected:user"
            or report["sums"]["not_admitted"] != len(expected) or failures != expected):
        raise SystemExit(f"expected {expected}, got {failures}")
