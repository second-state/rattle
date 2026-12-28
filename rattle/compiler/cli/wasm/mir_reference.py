# SPDX-License-Identifier: Apache-2.0
"""Check the scalar decoder against the compiler's own AnTT specifications."""

from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess

from checker import ROOT, THEORY, ensure_native, rebased


REFERENCE = {"RattleWasmReference", "RattleWasm.Observation", "Rattle-encoding-specs.File",
             "Rattle-mir-specs.Formats.PackedPackedFunction", "Rattle-mir-specs.Internal.Grammar",
             "Rattle-mir-specs.Internal.Sound", "Rattle-mir-specs.Items",
             "Rattle-mir-specs.Bodies", "Rattle-mir-specs.Meaning"}


def prepare(folder, *, linked=False):
    """Stage the same specs and type declarations as the native rechecker once per run."""
    if linked:
        ensure_native()
    subprocess.run(["bash", "bootstrap/recheck/claim.sh", "verified", folder], cwd=ROOT, check=True)
    crates = rebased(folder / "Claim")["mounts"]
    config = rebased(THEORY)
    config["mounts"]["RattleWasm"] = str(THEORY)
    config["mounts"]["RattleTypeCheck"] = rebased(ROOT / "logic/guarantees")["mounts"]["RattleTypeCheck"]
    for crate in ("Rattle.mir.specs", "Rattle.mir.types", "Rattle.encoding.specs",
                  "Rattle.codegen.specs", "Rattle.codegen.types"):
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
    Shapes.rvalue Shapes.operand Shapes.binary_op Shapes.unary_op Shapes.mode Shapes.function_ref Shapes.generic_arg
    Shapes.bulk_op Grammar.bulk_op Shapes.abort_kind Grammar.abort_kind Shapes.ordering Grammar.ordering
    Shapes.place Shapes.projection Shapes.intrinsic Shapes.arm Shape.u128 Parser.u128 Grammar.arm
    Grammar.function Grammar.entry Grammar.generics Grammar.term Grammar.ty Grammar.int_ty Grammar.statement
    Grammar.rvalue Grammar.operand Grammar.binary_op Grammar.unary_op Grammar.mode Grammar.function_ref Grammar.generic_arg
    Grammar.place Grammar.projection Grammar.intrinsic"""


def literal(data):
    return "[ " + ", ".join(map(str, data)) + " ]" if data else "[]"


def units(crate, inputs, work):
    """wasm.sh builds the application and its local dependencies together in dependency order."""
    local = [path for path in map(Path, inputs) if path.parent == work]
    matches = [path for path in local if path.name.split(".", 1)[0] == crate]
    if len(matches) != 1 or matches[0] != local[-1]:
        raise ValueError("expected one application MIR unit")
    return local[-1], local[:-1]


def payload(path):
    """Keep the original checksummed (Unit, Foreign) after the compiler header and limits."""
    data = path.read_bytes()
    line, newline, rest = data.partition(b"\n")
    if (not newline or not line.startswith(b"rattle ") or not line.endswith(b" mir")
            or len(rest) < 8):
        raise ValueError("expected a Rattle MIR header")
    offset = 8 + int.from_bytes(rest[:8], "little")
    # disk::read_with_limits has already checked the versions and the
    # checksum of the four-byte depth limit before the codegen payload.
    if rest[offset:offset + 4] != (128).to_bytes(4, "little") or len(rest) < offset + 12 + 11:
        raise ValueError("invalid application MIR limits or truncated payload")
    return rest[offset + 12:]


def declarations(payload):
    """Propose packed rows in linker order. AnTT checks both parsers and the full linked program."""
    data = BytesIO(payload[:-8])

    def take(size):
        chunk = data.read(size)
        if len(chunk) != size:
            raise ValueError("truncated MIR item")
        return chunk

    def count():
        first = take(1)[0]
        return first if first < 255 else int.from_bytes(take(4), "little")

    def rows():
        # UnitNamed stores an ItemId, a compact name and a length-prefixed body.
        for _ in range(count()):
            key = int.from_bytes(take(8), "little")
            take(count())
            size = take(4)
            yield key, size + take(int.from_bytes(size, "little"))

    for _ in rows():  # Skip the function table.
        pass
    yield from rows()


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
