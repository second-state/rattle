# SPDX-License-Identifier: Apache-2.0
"""Generate and check execution claims against ordinary Wasm code and projected MIR."""

import argparse
from dataclasses import dataclass
from itertools import groupby
import json
import re
import subprocess

from checker import SIMULATION, check
import mir_reference as reference


# Only fixed constructor names and numbers are emitted into AnTT. The
# proposed image, including the grouping of locals, is re-encoded in File.
SIMPLE = {
    "unreachable": "unreachable", "nop": "nop", "drop": "discard", "select": "select", "block": "block",
    "loop": "loop", "if": "if_then", "else": "otherwise", "end": "end_block", "return": "return",
    "memory.size": "memory_size", "memory.grow": "memory_grow", "memory.fill": "memory_fill",
    "memory.copy": "memory_copy",
    "i32.eqz": "eqz", "i32.eq": "eq", "i32.ne": "ne", "i32.lt_u": "lt_u", "i32.gt_u": "gt_u",
    "i32.le_u": "le_u", "i32.ge_u": "ge_u",
    "i32.clz": "clz32", "i32.ctz": "ctz32", "i32.popcnt": "popcnt32",
    "i32.add": "add", "i32.sub": "sub", "i32.mul": "mul", "i32.div_u": "div_u", "i32.rem_u": "rem_u",
    "i32.and": "and32", "i32.or": "or32", "i32.xor": "xor32", "i32.shl": "shl32", "i32.shr_u": "shr_u32",
    "i32.rotl": "rotl32", "i32.rotr": "rotr32",
    "i64.eqz": "eqz64", "i64.eq": "eq64", "i64.ne": "ne64", "i64.lt_u": "lt_u64", "i64.gt_u": "gt_u64",
    "i64.le_u": "le_u64", "i64.ge_u": "ge_u64",
    "i64.clz": "clz64", "i64.ctz": "ctz64", "i64.popcnt": "popcnt64",
    "i64.add": "add64", "i64.sub": "sub64", "i64.mul": "mul64", "i64.div_u": "div_u64",
    "i64.rem_u": "rem_u64",
    "i64.and": "and64", "i64.or": "or64", "i64.xor": "xor64", "i64.shl": "shl64", "i64.shr_u": "shr_u64",
    "i64.rotl": "rotl64", "i64.rotr": "rotr64",
    "i32.wrap_i64": "wrap_i64", "i64.extend_i32_u": "extend_i32_u",
}
INDEXED = {
    "call": "call", "br": "br", "br_if": "br_if", "local.get": "local_get",
    "local.set": "local_set", "local.tee": "local_tee", "global.get": "global_get",
    "global.set": "global_set",
}
MEMORY = {
    "i32.load8_u": ("load8", 1), "i32.store8": ("store8", 1),
    "i32.load16_u": ("load16_with", 2), "i32.store16": ("store16_with", 2),
    "i32.load": ("load32_with", 4), "i32.store": ("store32_with", 4),
    "i64.load8_u": ("load64_8", 1), "i64.store8": ("store64_8", 1),
    "i64.load16_u": ("load64_16", 2), "i64.store16": ("store64_16", 2),
    "i64.load32_u": ("load64_32", 4), "i64.store32": ("store64_32", 4),
    "i64.load": ("load64_with", 8), "i64.store": ("store64_with", 8),
    "v128.load": ("load128_with", 16), "v128.store": ("store128_with", 16),
}


def instruction(line):
    op, *args = line.split()
    if not args and op in SIMPLE:
        return SIMPLE[op]
    if op == "br_table" and args and all(x.isdecimal() for x in args):
        return f"br_table {reference.literal([int(x) for x in args[:-1]])} {int(args[-1])}"
    if op == "call_indirect" and len(args) == 2 and args[0] == "(type" and args[1].isdecimal():
        return f"call_indirect {int(args[1])}"
    if op in INDEXED and len(args) == 1 and args[0].isdecimal():
        return f"{INDEXED[op]} {int(args[0])}"
    if op in ("i32.const", "i64.const") and len(args) == 1:
        bits = 32 if op == "i32.const" else 64
        return f"{'const' if bits == 32 else 'const64'} {int(args[0]) % (1 << bits)}"
    if op in MEMORY:
        name, width = MEMORY[op]
        fields = {}
        for arg in args:
            kind, _, value = arg.partition("=")
            if kind not in ("offset", "align") or kind in fields or not value.isdecimal():
                raise ValueError(f"invalid memory argument in {line}")
            fields[kind] = int(value)
        align = fields.get("align", width)
        if align not in (1, 2, 4, 8, 16) or align > width:
            raise ValueError(f"invalid alignment in {line}")
        hint = f" align{align}" if width > 1 else ""
        return f"{name}{hint} {fields.get('offset', 0)}"
    raise ValueError(f"unsupported instruction {line}")


def local_types(kinds):
    return reference.literal([f"{kind}_local" for kind in kinds])


# WABT prints the same lists in the type section and on defined functions.
SIGNATURE = r"(?: \(param((?: i(?:32|64))+)\))?(?: \(result((?: i(?:32|64))+)\))?"


def disassemble(module):
    wat = subprocess.check_output(["wasm2wat", "--no-debug-names", module], text=True)
    imports = re.findall(r'^  \(import "([^"]+)" "([^"]+)"', wat, re.MULTILINE)
    if imports != [("wasi_snapshot_preview1", "proc_exit")]:
        raise ValueError("unexpected host interface")
    start = re.search(r'\(export "_start" \(func (\d+)\)\)', wat)
    if not start:
        raise ValueError("missing _start export")
    entry = int(start[1])
    names = subprocess.check_output(["wasm-objdump", "-x", "-j", "Function", module], text=True)
    labels = ["proc_exit", *re.findall(r"func\[\d+\] .*?<(.+)>", names)]
    symbols = ", ".join(reference.literal(label.encode()) for label in labels)
    # Propose the immutable table for execution. File.projected checks
    # every slot against MIR and re-encodes the complete element section.
    elements = re.findall(r"^  \(elem \(;0;\) \(i32.const 1\) func((?: \d+)+)\)\)?$", wat, re.MULTILINE)
    refs = [int(x) for x in elements[0].split()] if elements else []
    functions = [f"linked_host {reference.literal(refs)}" if refs else "exit_host"]
    # Host intrinsics can intern a type without adding a function to the
    # module. Preserve gaps in the sequence of first uses. Link.types
    # still reconstructs every function's type number from its signature.
    types = {int(i): f"({local_types(args.split())}, {local_types(results.split())})"
             for i, args, results in re.findall(
                 r"^  \(type \(;(\d+);\) \(func" + SIGNATURE + r"\)\)$", wat, re.MULTILINE)}
    following = 2  # main and proc_exit
    bodies = {}
    for header, body in re.findall(r"^  \(func (.+)\n((?:    .*\n)+)", wat, re.MULTILINE):
        signature = re.fullmatch(r"\(;\d+;\) \(type (\d+)\)" + SIGNATURE, header)
        if not signature:
            raise ValueError(f"unsupported signature {header}")
        index = int(signature[1])
        if index not in types:
            raise ValueError(f"unsupported type {index}")
        prior = []
        for i in range(following, index):
            if i not in types:
                raise ValueError(f"unsupported auxiliary type {i}")
            prior.append(types[i])
        following = max(following, index + 1)
        params = (signature[2] or "").split()
        results = (signature[3] or "").split()
        # WABT annotates each br_table target separately. Keep every depth.
        lines = [re.sub(r"\(;.*?;\)", "", line.partition(";;")[0]).strip().rstrip(")")
                 for line in body.splitlines()]
        locals_ = lines.pop(0).split()[1:] if lines[0].startswith("(local ") else []
        if not set(locals_) <= {"i32", "i64"}:
            raise ValueError("unsupported local type")
        if prior or len(results) > 1 or "i64" in params + results + locals_:
            args = local_types(params)
            runs = reference.literal([f"({len(list(run))}, {kind}_local)" for kind, run in groupby(locals_)])
            if prior or len(results) > 1:
                form = f"defined_full {reference.literal(prior)} {args} {runs} {local_types(results)}"
            else:
                output = f"(some {results[0]}_local)" if results else "none"
                form = f"defined_typed {args} {runs} {output}"
        else:
            form = f"defined {len(params)} {len(locals_)} {str(bool(results)).lower()}"
        ops = [instruction(line) for line in lines]
        bodies[len(functions)] = ops
        functions.append(f"{form} [ {', '.join(ops)} ]")
    return entry, functions, symbols, names, bodies, wat


# encoding::to_payload starts with a little-endian length and the
# Declaration tag. AnTT independently reads and checks each payload.
DECLARATION_TAGS = {"type": 0, "impl": 1, "thread_local": 2, "static": 3}


class Declarations(dict):
    """Keep placement hints separate from the bytes checked by both MIR parsers."""

    def __init__(self):
        super().__init__()
        self.locations = {}
        self.sizes = {}


def projected_tables(output):
    """Only numeric data from the compiler can enter a proof."""
    functions, declarations = {}, Declarations()
    counts = dict.fromkeys(DECLARATION_TAGS, 0)
    for line in output.splitlines():
        row = json.loads(line)
        if not isinstance(row, list):
            raise ValueError("invalid MIR projection row")
        address = size = None
        if len(row) == 5 and row[0] in ("static", "thread_local"):
            size = row.pop()
            if type(size) is not int or not 0 <= size < 2**32:
                raise ValueError("invalid static size")
        if len(row) == 4 and row[0] in ("static", "thread_local"):
            address = row.pop()
            if type(address) is not int or not 0 <= address < 2**32:
                raise ValueError("invalid static address")
        if len(row) == 3 and isinstance(row[0], str) and row[0] in DECLARATION_TAGS:
            table = declarations
            kind, key, payload = row
            counts[kind] += 1
            if counts[kind] > (64 if kind == "type" else 32):
                raise ValueError(f"too many projected {kind}s")
        elif len(row) == 2 and not declarations:
            table = functions
            kind = None
            key, payload = row
        else:
            raise ValueError("invalid MIR projection row")
        if type(key) is not int or not 0 <= key < 2**64 or key in table:
            raise ValueError("invalid or duplicate MIR item ID")
        if (not isinstance(payload, list) or not 4 <= len(payload) <= 4096
                or any(type(b) is not int or not 0 <= b < 256 for b in payload)):
            raise ValueError("invalid packed MIR")
        if kind and (len(payload) < 5 or payload[4] != DECLARATION_TAGS[kind]):
            raise ValueError("unexpected packed declaration tag")
        table[key] = bytes(payload)
        if address is not None:
            declarations.locations[key] = address
        if size is not None:
            declarations.sizes[key] = size
    if not 1 <= len(functions) <= 512:
        raise ValueError("expected 1 to 512 projected MIR functions")
    return functions, declarations


def projection(output):
    functions, declarations = projected_tables(output)
    if declarations:
        raise ValueError("expected a function-only projection")
    return functions


REPLAY_IMPORTS = reference.IMPORTS + """from Prim.Native.Nat use ℕ, ◌-◌, ◌≤◌
from RattleBehavior.Behavior use Allows
from RattleTrees.Proofs.Tree use pure-bind, root-bind, root-generate, root-node
from RattleWasm.Command use initial, source
use RattleWasm.Entry
from RattleWasm.Execution use Gives, exit_of, outcome
from RattleWasm.File use compiled
from RattleWasm.Machine use State, elapsed, run, same_end, within
from RattleWasm.Module use
    align16, load128_with, store128_with,
    Bytes, Image, add, add64, align1, align2, align4, align8, and32, and64, block, br, br_if, br_table,
    call, call_indirect, linked_host, clz32, clz64, const, const64, ctz32, ctz64,
    defined, defined_full, defined_typed, discard,
    div_u, div_u64, end_block, eq, eq64, eqz, eqz64, exit_host, extend_i32_u, ge_u, ge_u64, global_get,
    global_set, gt_u, gt_u64, i32_local, i64_local, if_then, le_u, le_u64, load16_with, load32_with,
    load64_16, load64_32, load64_8, load64_with, load8, local_get, local_set, local_tee, loop, lt_u,
    lt_u64, memory_copy, memory_fill, memory_grow, memory_size, mul, mul64, ne, ne64, nop, or32, or64,
    otherwise, popcnt32, popcnt64, rem_u, rem_u64, return, rotl32, rotl64, rotr32, rotr64, select, shl32,
    shl64, shr_u32, shr_u64, store16_with, store32_with, store64_16, store64_32, store64_8, store64_with,
    store8, sub, sub64, unreachable, wrap_i64, xor32, xor64
from RattleWasm.Placement use Bases, infer, supplied
from RattleWasm.Replay use prove, replay, sync
from RattleWasm.Serial use silent_only
use RattleWasm.Compute
use RattleWasm.Dirty
use RattleWasm.Incremental
from RattleWasm.Simulation use last
from RattleWasm.Status use expected
from RattleWasm.Termination use terminal
use RattleWasmReference as Reference
from RattleWasmReference use Certificate, Verified, certify, source as compiler_source
from std.Bool use false, true
from std.List use List, [], ◌∷◌
from std.Option use none, some
from std.Path use refl, subst, sym, ◌≡◌
"""


def image_input(module, table, *, binary=None, watch_maps=False):
    entry, functions, symbols, names, bodies, wat = disassemble(module)
    mapper = ""
    if watch_maps:
        def hook(name):
            matches = re.findall(rf"func\[(\d+)\] .*?<wasi::pages::{name}>$", names, re.MULTILINE)
            if len(matches) > 1:
                raise ValueError(f"ambiguous wasi::pages::{name}")
            return f"some {int(matches[0])}" if matches else "none"

        mapper = f"abbrev page_mapper : Refusal.Hooks\npage_mapper = ({hook('map')}, {hook('remap')})\n"

    main = next(iter(table))
    return entry, main, bodies, wat, REPLAY_IMPORTS + reference.alignment(table) + f"""
abbrev program : Image
program = [ {', '.join(functions)} ]

abbrev bytes : Bytes
bytes = {reference.literal(module.read_bytes() if binary is None else binary)}

abbrev labels : List Bytes
labels = [ {symbols} ]
{mapper}"""


def command_input(module, table, stack, *, binary=None):
    entry, main, bodies, _, header = image_input(module, table, binary=binary)
    return entry, main, bodies, header + f"""
encoded : compiled entries {main} program {entry} {stack} labels ≡ some bytes
encoded = refl

abbrev launch : State
launch = initial program {entry} {stack}
"""


def replay_input(module, table, stack, budget, *, overflow=False, override=None, at=None, binary=None):
    entry, main, bodies, header = command_input(module, table, stack, binary=binary)
    span = "duration - 7" if overflow else "duration"
    if at is not None:
        span = str(at)
    placements = "infer" if override is None else f"supplied {reference.literal(override)}"
    return entry, main, bodies, header + f"""
abbrev duration : ℕ
duration = elapsed program {budget} launch

bounded : duration ≤ {budget}
bounded = within program {budget} (initial program {entry} {stack})

stable : run program duration (initial program {entry} {stack})
    ≡ run program {budget} (initial program {entry} {stack})
stable = same_end program {budget} (initial program {entry} {stack})

abbrev ticks : ℕ
ticks = {span}

abbrev bases : Bases
bases = {placements}
"""


def incremental(goal, program, tls, main, bases, world, expected, initial):
    """Keep the Wasm effects, synchronized bytes and MIR result in separate kernel checks."""
    run = f"ticks {program} silent_only {tls} entries program {main} {bases} {world} ticks launch"
    return f"""effects : Dirty.Checked program ticks launch
effects = refl

compared : Incremental.CheckedMoves {run}
compared = refl

{goal}
checked = Incremental.replay {run} (last {expected}) {initial} effects refl compared"""


def replay_claim(module, table, stack, expected, *, budget=512, override=None, binary=None):
    entry, main, bodies, header = replay_input(module, table, stack, budget, override=override, binary=binary)
    program = f"(source entries {main} {stack}).program"
    goal = f"""checked : replay {program} entries program ticks false bases
    (Entry.initial {main}) (initial program {entry} {stack}) ≡ some (last {expected})"""
    if any("memory_grow" in body for body in bodies.values()):
        proof = incremental(goal, program, "(λ _. 0)", main, "bases", "Entry.world", expected, "refl")
    else:
        proof = f"""{goal}
checked = Compute.replay ticks {program} silent_only (λ _. 0) sync entries program
    {main} bases Entry.world ticks launch (last {expected}) true refl refl refl"""
    return header + f"""
{proof}

before_exit : outcome (run program (duration - 1) (initial program {entry} {stack})) ≡ none
before_exit = refl

observed : outcome (run program ticks (initial program {entry} {stack}))
    ≡ some (expected {1024 + stack} {expected})
observed = refl

certificate : Certificate bytes entries {main} {stack} program {entry} ticks labels
certificate = certify aligned (record {{
    emitted = encoded;
    refines = (prove entries {main} {stack} program {entry} {expected} ticks bases omega checked observed).0;
}})

sample : Verified bytes entries {main} {stack} program {entry} labels
    × Allows (compiler_source entries {main} {stack}) (λ _ _. false) (terminal {expected} [])
sample = (Reference.verify (Reference.returns certificate),
    certificate.refines.all_exits ticks {expected}
    (exit_of (run program ticks (initial program {entry} {stack})) {expected}
        (subst (λ end. Gives end {expected}) (sym observed) refl)))
"""


STATIC_MODULES = {"RattleWasm.Data", "RattleWasm.Protected", "RattleWasm.ReplayRange",
                  "RattleWasm.Tile", "RattleWasm.StaticArray",
                  "RattleWasm.Statics", "RattleWasmReference.Loaded",
                  "Rattle-mir-specs.Formats.PackedPackedDeclaration", "Rattle-mir-specs.Constants"}
STATIC_CHECKS = {"packed", "declared", "initialized", "apart", "fits", "agrees"}
DECLARATION_RULES = """
    Shapes.thread_local Grammar.thread_local
    Shape.bool Shape.single Shapes.declaration Shapes.static Shapes.constant
    Grammar.declaration Grammar.static Grammar.constant Constants.constants_of
    Shapes.impl Shapes.impl_constant Shapes.method Grammar.impl Grammar.impl_constant Grammar.method
    Shape.i64 Shape.option Shapes.type_definition Shapes.repr
    Parser.i64 Parser.option Parser.pair Grammar.type_definition Grammar.repr"""


def wat_bytes(text):
    """Read WABT's quoted bytes. AnTT independently re-encodes the entire section."""
    result = bytearray()
    at = 0
    while at < len(text):
        if text[at] != "\\":
            result.extend(text[at].encode())
            at += 1
        elif at + 1 < len(text) and text[at + 1] in ('"', "'", "\\"):
            result.append(ord(text[at + 1]))
            at += 2
        else:
            pair = text[at + 1:at + 3]
            if not re.fullmatch("[0-9a-fA-F]{2}", pair):
                raise ValueError("unexpected WAT byte escape")
            result.append(int(pair, 16))
            at += 3
    return bytes(result)


def static_extent(declarations):
    # The size hint only changes how the proof is divided. In particular
    # a missing or underestimated size can never shorten the last check.
    return max((size for key, size in getattr(declarations, "sizes", {}).items()
                if declarations[key][4] == DECLARATION_TAGS["static"]), default=0)


def initial_image(args, pages, extent):
    """Bound each kernel check independently, including the final suffix."""
    state = f"(Statics.first {args} locations) (Data.load (empty {pages}) segments)"
    goal = f"agrees : sync {state} ≡ true"
    # Looking up a byte in a MIR list can cost more at higher offsets.
    # Bound the amount of proof text generated even for a huge hint.
    cuts = []
    for start, end, width in [(0, 16384, 4096), (16384, 32768, 2048), (32768, 65536, 1024)]:
        cuts.extend(range(start + width, min(extent, end + 1), width))
    if not cuts:
        return f"{goal}\nagrees = refl"
    parts = []
    for i, (lo, hi) in enumerate(zip([0] + cuts, cuts + [None])):
        limit = "none" if hi is None else f"(some {hi})"
        parts.append(f"image_{i} : ReplayRange.ImagePart {state} {lo} {limit}\nimage_{i} = refl")
    proof = f"image_{len(cuts)}"
    for i in reversed(range(len(cuts))):
        proof = f"(image_{i}, {proof})"
    parts.append(f"{goal}\nagrees = ReplayRange.checked_image {state} {reference.literal(cuts)} {proof}")
    return "\n\n".join(parts)


def static_input(module, table, declarations, stack, *, binary=None, watch_maps=False):
    entry, main, bodies, wat, header = image_input(module, table, binary=binary, watch_maps=watch_maps)
    memory = re.findall(r"^  \(memory \(;0;\) (\d+)\)", wat, re.MULTILINE)
    if len(memory) != 1:
        raise ValueError("expected one memory32")
    pages = int(memory[0])
    segments = []
    for address, encoded in re.findall(r'^  \(data \(;\d+;\) \(i32.const (-?\d+)\) "(.*)"\)', wat, re.MULTILINE):
        payload = wat_bytes(encoded)
        segments.append(f"({int(address) % (1 << 32)}, {reference.literal(payload)})")
    rows = [f"({key}, {reference.literal(data)})" for key, data in declarations.items()]
    args = f"entries {main} {stack} items"
    locations = [f"({key}, {base})" for key, base in getattr(declarations, "locations", {}).items()]
    loaded = f"bytes entries rows {main} {stack} items locations program {entry} {pages} segments labels"
    common = """use Rattle.mir.specs.Constants
from RattleWasm.Packed use Item
from RattleMemory.Result use done
use RattleWasm.Data
use RattleWasm.ReplayRange
use RattleWasm.Protected
from RattleWasm.File use projected
from RattleWasm.Memory use empty
from RattleWasm.Module use Segments
from RattleWasm.Replay use replay_with
use RattleWasm.Observation
use RattleWasm.Statics
use RattleWasmReference.Loaded
""" + header + f"""
abbrev rows : Table
rows = {reference.literal(rows)}

abbrev locations : Statics.Locations
locations = {reference.literal(locations)}

abbrev segments : Segments
segments = {reference.literal(segments)}

abbrev items : List Item
items = elim (Statics.decoded rows) [ some xs ↦ xs | none ↦ [] ]

encoded : projected (Statics.src {args}).program.declarations entries program
    {entry} {stack} {pages} segments labels ≡ some bytes
encoded = refl

packed : Statics.decoded rows ≡ some items
packed = refl

declared : Loaded.declarations rows ≡ some items
{reference.UNFOLDING}{DECLARATION_RULES}
declared = refl

initialized : Statics.initial {args} locations ≡ done (Statics.blocks {args} locations)
initialized = Statics.loaded {args} locations refl

apart : Data.separate (Statics.blocks {args} locations) ≡ true
apart = refl

fits : Data.valid {1024 + stack} {pages} segments ≡ true
fits = refl

{initial_image(args, pages, static_extent(declarations))}

abbrev launch : State
launch = Statics.entry program {entry} {stack} {pages} segments

"""
    return entry, main, bodies, common, pages, loaded


def duration_input(budget):
    return f"""
abbrev duration : ℕ
duration = elapsed program {budget} launch

bounded : duration ≤ {budget}
bounded = within program {budget} launch

stable : run program duration launch ≡ run program {budget} launch
stable = same_end program {budget} launch

"""


def mapping_check(args, expected, growth):
    """Keep the per-tactic work bounded for repeated checks of a full host page."""
    tactic = "simp (pure-bind, root-bind, root-node, root-generate) steps 32000000"
    if not growth:
        return tactic
    # These are offsets within each block. The last proof always covers
    # the whole suffix, even for blocks larger than the requested growth.
    cuts = [16384, 32768, 49152]
    proof = tactic
    for _ in cuts:
        proof = f"({tactic},\n        {proof})"
    return f"""ReplayRange.checked (tracing (Statics.src {args}).program) entries program ticks false infer
    (Statics.first {args} locations) launch (Refusal.last {expected} sizes) {reference.literal(cuts)}
    {proof}"""


def page_basis(growth_budget):
    return "PageBudget.host_pages" if growth_budget == "wasm" else "PageBudget.exact"


def refusal_claim(module, table, stack, expected, sizes, *, growth=0, growth_budget="mir",
                  statics=None, budget=512, binary=None):
    entry, main, _, header, pages, loaded = static_input(
        module, table, statics or {}, stack, binary=binary, watch_maps=True)
    args = f"entries {main} {stack} items"
    basis = page_basis(growth_budget)
    return """use RattleWasm.PageBudget
use RattleWasm.Refusal
from RattleWasm.ReplayMir use tracing
from RattleWasm.ReplayEvent use idle
""" + header + duration_input(budget) + f"""
abbrev ticks : ℕ
ticks = duration

abbrev sizes : List ℕ
sizes = {reference.literal(sizes)}

checked : replay_with (tracing (Statics.src {args}).program) entries program ticks false infer
    (Statics.first {args} locations) launch ≡ some (Refusal.last {expected} sizes)
unfolding RattleTrees.Tree.iterate
checked = {mapping_check(args, expected, growth)}

before_exit : outcome (run program (duration - 1) launch) ≡ none
before_exit = refl

observed : outcome (run program ticks launch) ≡ some (expected {1024 + stack} {expected})
observed = refl

measured : Refusal.meter program page_mapper launch (Refusal.settled []) ticks ≡ Refusal.complete sizes {growth}
measured = refl

audited : Refusal.audit {basis} (Statics.src {args}) entries program page_mapper ticks launch
    (Refusal.settled []) idle 0 (Statics.first {args} locations) ≡ some (Refusal.last {expected} sizes)
unfolding RattleTrees.Tree.iterate
audited = simp (pure-bind, root-bind, root-node, root-generate) steps 32000000

certificate : Refusal.Execution {basis} (Statics.src {args}) program page_mapper launch ticks {expected} sizes {growth}
certificate = Refusal.prove {basis} {args} locations program {entry} {pages} segments page_mapper ticks {expected}
    sizes {growth} omega initialized apart checked observed measured audited

sample : Loaded.Refusals {loaded} {basis} page_mapper ticks {expected} sizes {growth}
sample = record {{
    file = Loaded.verify_refusals {loaded} {basis} page_mapper encoded aligned packed declared initialized apart fits agrees
        certificate.refines;
    named = (refl, refl);
    typed = refl;
    byte_code = certificate.byte_code;
    reaches = certificate.reaches;
    measured = certificate.measured;
}}
"""


def static_sample(loaded, result):
    return f"""
sample : Loaded.Verified {loaded}
sample = Loaded.verify {loaded} encoded aligned packed declared initialized apart fits agrees
    (Observation.{result} certificate)
"""


def static_return(args, main, stack, pages, expected, replay, declarations, bodies):
    goal = f"checked : {replay} ≡ some (last {expected})"
    compute = f"Compute.replay ticks (Statics.src {args}).program silent_only (Statics.tls {args} locations)"
    first = f"(Statics.first {args} locations)"
    if any("memory_grow" in body for body in bodies.values()):
        return incremental(goal, f"(Statics.src {args}).program", f"(Statics.tls {args} locations)",
                           main, "infer", f"(Compute.initial_world {first})", expected,
                           f"(Incremental.saved {first} (Dirty.memory launch) agrees)")
    if static_extent(declarations) < 512:
        return f"""{goal}
checked = {compute} sync entries program {main} infer
    (Compute.initial_world {first}) ticks launch (last {expected}) true refl refl refl"""

    statics = [(key, data) for key, data in declarations.items() if data[4] == DECLARATION_TAGS["static"]]
    count = len(statics)
    blocks = f"(Statics.blocks {args} locations)"
    memory = f"(Data.load (empty {pages}) segments)"
    start = f"ReplayRange.prepared contents {first}"
    policy = f"(Statics.policy {args} locations) entries program"
    writes = ("store", "memory_copy", "memory_fill", "memory_grow")
    if any(op.startswith(writes) for body in bodies.values() for op in body):
        # The last byte of a packed static proposes its writable flag.
        # AnTT compares the entire proposed state to the actual MIR loader.
        if all(key in declarations.sizes for key, _ in statics):
            headers = [f"({key}, {declarations.locations[key]}, {declarations.sizes[key]}, "
                       f"{str(bool(data[-1])).lower()})" for key, data in statics]
            start = f"Protected.placed {main} contents {reference.literal(headers)}"
        # Select a contiguous run of large blocks. Small writable
        # statics and thread locals may sit on either side of the run.
        # The proof rechecks each block against the actual interval.
        spans = []
        for address, size in sorted((declarations.locations[key], declarations.sizes[key])
                                    for key, _ in statics if key in declarations.sizes
                                    and declarations.sizes[key] >= 512):
            if spans and spans[-1][1] == address:
                spans[-1] = (spans[-1][0], address + size)
            else:
                spans.append((address, address + size))
        lo, hi = max(spans, key=lambda span: span[1] - span[0])
        interval = f"{lo} {hi}"
        retained = f"(Protected.remember {interval} {memory} {count} start saved)"
        guard = f"(Protected.guard {interval} {memory} {count})"
        audit = f"""protected : Protected.Checked {interval} program ticks launch
protected = refl

"""
        proof = f"""Protected.reuse {interval} {memory} {count}
    {policy} (last {expected}) ticks infer start launch refl protected"""
    else:
        audit = ""
        retained = "saved"
        guard = f"(ReplayRange.cached {count})"
        proof = f"ReplayRange.reuse {policy} ticks false infer start launch (last {expected}) {count}"
    return f"""unfoldable contents : ℕ → RattleLanguage.Bytes.Bytes
contents = ReplayRange.contents {blocks}

abbrev start : RattleMachine.Machine.State
start = {start}

saved : ReplayRange.matches_prefix {memory} (ReplayRange.prefix {count} start) ≡ true
unfolding contents
saved = ReplayRange.remember {first} {memory} agrees

{audit}reused : replay_with {policy} ticks false infer start launch ≡ some (last {expected})
unfolding contents
reused = {proof}
    ({compute} {guard} entries program {main} infer
        (Compute.initial_world start) ticks launch (last {expected}) _ {retained} refl refl)

{goal}
unfolding contents
checked = reused"""


def static_claim(module, table, declarations, stack, expected, *, cycle=None, budget=512, binary=None):
    if cycle and (cycle[0] < 0 or cycle[1] < 1 or sum(cycle) > budget):
        raise ValueError("invalid static cycle bounds")
    if cycle:
        budget = cycle[0]
    entry, main, bodies, header, pages, loaded = static_input(module, table, declarations, stack, binary=binary)
    args = f"entries {main} {stack} items"
    common = header + duration_input(budget)
    proof = f"""(Statics.src {args}) (Statics.policy {args} locations) entries program (Statics.first {args} locations) launch"""
    start = f"""(Statics.starts {args} locations initialized) (Data.disjoint (Statics.blocks {args} locations) apart)"""
    replay = f"replay_with (Statics.policy {args} locations) entries program ticks false infer (Statics.first {args} locations) launch"
    if cycle:
        prefix, period = cycle
        result = "diverges"
        claim = """use RattleWasm.Cycle
from RattleWasm.Divergence use Diverges
""" + common + f"""
abbrev ticks : ℕ
ticks = {prefix}

checked : Cycle.RepeatsWith (Statics.policy {args} locations) entries program {period - 1} infer
    ({replay}) (run program ticks launch)
unfolding RattleTrees.Tree.iterate
checked = simp (pure-bind, root-bind, root-node, root-generate, Cycle.shadow, Cycle.shadow_across)

observed : run program {period} (run program ticks launch) ≡ run program ticks launch
observed = refl

certificate : Diverges (Statics.src {args}) program launch
certificate = Cycle.prove_from {proof} ticks {period - 1} infer infer {start} checked observed
"""
    elif expected == "overflow":
        result = "overflow_from"
        claim = """from RattleWasm.Execution use trap
use RattleWasm.Trap
""" + common + f"""
abbrev ticks : ℕ
ticks = duration - 7

checked : Trap.refused ({replay}) (run program ticks launch) ≡ true
unfolding RattleTrees.Tree.iterate
checked = simp (pure-bind, root-bind, root-node, root-generate)

before_trap : outcome (run program (duration - 1) launch) ≡ none
before_trap = refl

observed : outcome (run program duration launch) ≡ some trap
observed = refl

certificate : Trap.OverflowFrom (Statics.src {args}) (Statics.first {args} locations) program launch ticks
certificate = Trap.prove_from {proof} ticks infer {start} checked
"""
    else:
        result = "returns_from"
        claim = """use RattleLanguage.Bytes
use RattleMachine.Machine
from RattleWasm.Command use ExecutionFrom
""" + common + f"""
abbrev ticks : ℕ
ticks = duration

{static_return(args, main, stack, pages, expected, replay, declarations, bodies)}

before_exit : outcome (run program (duration - 1) launch) ≡ none
before_exit = refl

observed : outcome (run program duration launch) ≡ some (expected {1024 + stack} {expected})
observed = refl

certificate : ExecutionFrom (Statics.src {args}) {stack} program launch duration
certificate = (Statics.prove {args} locations program {entry} {pages} segments {expected} duration
    omega initialized apart checked observed).0
"""
    return claim + static_sample(loaded, result)


SUMMARY_MODULES = {"RattleWasm.Summary", "RattleWasm.SummaryRun", "RattleWasm.SummaryCall", "RattleWasm.Descend",
                   "RattleWasm.Recursion"}


def store_modules(helpers):
    if not any("stored_byte" in helper for helper in helpers):
        return set()
    required = {"RattleWasm.Borrows", "RattleWasm.StorePrefix", "RattleWasm.StoreCall", "RattleWasm.SummaryStore"}
    if any("return_byte" in helper for helper in helpers):
        required.update({"RattleWasm.ArrayIndex", "RattleWasm.IndexedCode",
                         "RattleWasm.IndexedStore", "RattleWasm.StorePath"})
    if any("stored_byte" in helper and "return_byte" not in helper for helper in helpers):
        required.add("RattleWasm.RecursiveStore")
    return required


def summary_claim(module, table, stack, expected, *, budget=512, binary=None, statics=None):
    overflow = expected == "overflow"
    if statics:
        entry, main, bodies, header, _, loaded = static_input(module, table, statics, stack, binary=binary)
        args = f"entries {main} {stack} items"
        src = f"(Statics.src {args})"
        first = f"(Statics.first {args} locations)"
        policy = f"(Statics.policy {args} locations)"
        began = f"(Statics.starts {args} locations initialized) (Data.disjoint (Statics.blocks {args} locations) apart)"
        check = f"Summary.check_with {policy} entries plan false {first} launch"
        world = f"(record Entry.world {{ memory = Statics.blocks {args} locations }})"
        tls = f"(Statics.tls {args} locations)"
        result = "certificate"
        sample = static_sample(loaded, "overflow_from" if overflow else "returns_from")
    else:
        entry, main, bodies, header = command_input(module, table, stack, binary=binary)
        src = f"(source entries {main} {stack})"
        check = f"Summary.check entries plan false (Entry.initial {main}) launch"
        world = "Entry.world"
        tls = "(λ _. 0)"
        result = "certificate.refines"
        outcome = "overflows" if overflow else "returns"
        sample = f"""
sample : Verified bytes entries {main} {stack} program {entry} labels
sample = Reference.verify (Reference.{outcome} certificate)
"""
    # Propose a branch count and base value. AnTT checks both bodies,
    # including every call site even when the argument is zero.
    helpers = []
    picker = "(λ _. none)"
    items = "items" if statics else "[]"
    for index, ident in enumerate(list(table)[1:], 3):
        body = bodies.get(index, [])
        children = body.count(f"call {index}")
        if children not in (1, 2):
            continue
        # Classify constant byte stores by their position around the self-call.
        # AnTT checks the complete packed body and instruction sequence.
        writes = [(i, int(a.split()[1]), b) for i, (a, op, b) in enumerate(zip(body, body[1:], body[2:]))
                  if op == "store8 0" and a.startswith("const ")]
        leaves = [(tag, int(b.split()[1])) for _, tag, b in writes if b.startswith("const ")]
        if children == 1 and len(leaves) == 1:
            tag, value = leaves[0]
            if not (0 <= value < 256 and all(0 <= v < 256 for _, v, _ in writes)):
                continue
            helper = {"index": index, "result": value, "stored_byte": tag}
            mode = "StorePrefix.leaf"
            theory = "RecursiveStore"
            call = body.index(f"call {index}")
            prior = [v for i, v, b in writes if i < call and not b.startswith("const ")]
            later = [v for i, v, _ in writes if i > call]
            if len(prior) == 1:
                helper["descent_byte"] = prior[0]
                mode = f"(StorePrefix.each {prior[0]} omega)"
                if len(later) == 1:
                    helper["return_byte"] = later[0]
                    theory = "IndexedStore"
                    mode = (f"(IndexedStore.layout entries {ident}) "
                            f"(IndexedStore.pattern (IndexedStore.extent entries {ident}) "
                            f"{prior[0]} {later[0]} omega omega omega)")
            args = f"{ident} {index} {tag} {value}"
            proof = f"{theory}.prove {mode} {items} entries {main} {stack} program {args} refl refl omega omega"
            model = f"({theory}.model {mode} {tag})"
            picker = (f"(Summary.prefer (SummaryStore.select {model} {ident} {index} {value} "
                      f"({proof})) {picker})")
            helpers.append(helper)
            continue
        constants = [int(op.split()[1]) for prev, op in zip(body, body[1:])
                     if prev == "if_then" and op.startswith("const ")]
        kind = {(1, 1): "single", (2, 1): "twice", (2, 2): "split"}.get((children, len(constants)))
        if not kind or not 0 <= constants[0] < 256:
            continue
        value = constants[0]
        helper = {"index": index, "result": value}
        if children == 2:
            helper["children"] = 2
        if kind == "split":
            helper["decrements"] = [1, 2]
        helpers.append(helper)
        kind = f"Descend.{kind}"
        args = f"{ident} {index} {value}"
        proof = f"Descend.prove_for {kind} {items} entries {main} {stack} program {args} refl refl omega"
        picker = f"(Summary.prefer (SummaryCall.select {kind} {args} ({proof})) {picker})"
    if not helpers:
        raise ValueError("no candidate for a descending recursive call")
    stores = store_modules(helpers)
    if stores:
        header = "use RattleWasm.SummaryStore\n" + header
    if "RattleWasm.RecursiveStore" in stores:
        header = "use RattleWasm.StorePrefix\nuse RattleWasm.RecursiveStore\n" + header
    if "RattleWasm.IndexedStore" in stores:
        header = "use RattleWasm.IndexedStore\n" + header
    header = """use RattleWasm.Descend
use RattleWasm.Summary
use RattleWasm.SummaryCall
use RattleWasm.SummaryRun
from std.Path use ap
from Prim.Native.Nat use ◌<◌
""" + header
    if overflow:
        header = """from Prim.Native.Nat use ◌+◌
from RattleWasm.Execution use trap
use RattleWasm.Trap
use RattleWasm.SummaryGuard
from RattleWasmReference use OverflowCertificate, certify_overflow
""" + header
        if statics:
            certificate = f"""certificate : Trap.OverflowFrom {src} {first} program launch (SummaryGuard.at route)
certificate = SummaryGuard.prove_from {src} {policy} entries program {first} launch route
    {began} checked"""
        else:
            certificate = f"""certificate : OverflowCertificate bytes entries {main} {stack} program {entry} (SummaryGuard.at route) labels
certificate = certify_overflow aligned encoded
    (SummaryGuard.prove entries {main} {stack} program {entry} route checked)"""
    elif statics:
        header = "from RattleWasm.Command use ExecutionFrom\n" + header
        prove = (f"Summary.prove_from {src} {policy} entries {stack} program {first} launch "
                 f"{expected} plan omega {began} checked")
        certificate = f"""certificate : ExecutionFrom {src} {stack} program launch duration
certificate = ({prove}).0"""
    else:
        prove = f"Summary.prove entries {main} {stack} program {entry} {expected} plan omega checked"
        certificate = f"""certificate : Certificate bytes entries {main} {stack} program {entry} duration labels
certificate = certify aligned (record {{
    emitted = encoded;
    refines = ({prove}).0;
}})"""
    duration = "SummaryGuard.at route + 7" if overflow else "Summary.ticks plan"
    computed = (f"SummaryRun.agrees (Summary.replayed plan) {src}.program {tls} entries program "
                f"{main} {world} plan launch refl")
    claim = header + f"""
abbrev route : Summary.Route {{p = {src}.program}} {{code = program}}
route = Summary.route {picker} {budget} launch

abbrev plan : Summary.Plan {src}.program program
plan = route.0

abbrev duration : ℕ
duration = {duration}

summarized : Summary.replayed plan < duration
summarized = omega

bounded : duration ≤ {budget}
bounded = omega
"""
    if overflow:
        return claim + f"""
checked : SummaryGuard.reached route.1 ({check})
    ≡ true
checked = ap (SummaryGuard.reached route.1) ({computed})

{certificate}

observed : outcome (run program duration launch) ≡ some trap
observed = SummaryGuard.observed (run program duration launch) {result}.trapped_at

stable : run program duration launch ≡ run program {budget} launch
stable = SummaryGuard.stable program launch duration {budget} bounded {result}.trapped_at

""" + sample, helpers
    claim += f"""

checked : Summary.observe ({check})
    ≡ some (last {expected}, some (expected {1024 + stack} {expected}))
checked = ap Summary.observe ({computed})

{certificate}

observed : outcome (run program duration launch) ≡ some (expected {1024 + stack} {expected})
observed = let proof = {prove} in
    subst (λ n. outcome (run program duration launch) ≡ some (expected {1024 + stack} n))
      proof.1 proof.0.observed

stable : run program duration launch ≡ run program {budget} launch
stable = Summary.stable program launch duration {budget} {result}.code bounded
    {result}.reaches

"""
    return claim + sample, helpers


def overflow_claim(module, table, stack, *, budget=512, guard_at=None, binary=None):
    entry, main, _, header = replay_input(module, table, stack, budget, overflow=True, at=guard_at, binary=binary)
    return """from RattleBehavior.Behavior use overflowed
from RattleWasm.Execution use trap
from RattleWasm.Termination use terminal_status
use RattleWasm.Trap
from RattleWasmReference use OverflowCertificate, certify_overflow
""" + header + f"""
checked :
    let entry = initial program {entry} {stack} in
    let result = replay (source entries {main} {stack}).program entries program ticks false
        bases (Entry.initial {main}) entry in
    Trap.refused result (run program ticks entry) ≡ true
unfolding RattleTrees.Tree.iterate
checked = simp (pure-bind, root-bind, root-node, root-generate)

before_trap : outcome (run program (duration - 1) (initial program {entry} {stack})) ≡ none
before_trap = refl

observed : outcome (run program duration (initial program {entry} {stack})) ≡ some trap
observed = refl

certificate : OverflowCertificate bytes entries {main} {stack} program {entry} ticks labels
certificate = certify_overflow aligned encoded
    (Trap.prove entries {main} {stack} program {entry} ticks bases checked)

sample : Verified bytes entries {main} {stack} program {entry} labels
    × Allows (compiler_source entries {main} {stack}) (λ _ _. false) (terminal_status overflowed [])
sample = (Reference.verify (Reference.overflows certificate), certificate.refines.explains)
"""


def cycle_claim(module, table, stack, prefix, period, *, binary=None):
    if prefix < 0 or period <= 0:
        raise ValueError("a cycle requires a nonnegative prefix and positive period")
    entry, main, _, header = replay_input(module, table, stack, prefix, at=prefix, binary=binary)
    return """from RattleBehavior.Behavior use running
from RattleWasm.Divergence use Active
from RattleWasm.Termination use terminal_status
use RattleWasm.Cycle
from RattleWasmReference use DivergenceCertificate, certify_divergence
""" + header + f"""
checked :
    let entry = initial program {entry} {stack} in
    let p = (source entries {main} {stack}).program in
    let result = replay p entries program ticks false bases (Entry.initial {main}) entry in
    Cycle.Repeats p entries program {period - 1} infer result (run program ticks entry)
unfolding RattleTrees.Tree.iterate
checked = simp (pure-bind, root-bind, root-node, root-generate, Cycle.shadow, Cycle.shadow_across)

observed :
    let top = run program ticks (initial program {entry} {stack}) in
    run program {period} top ≡ top
observed = refl

certificate : DivergenceCertificate bytes entries {main} {stack} program {entry} labels
certificate = certify_divergence aligned encoded
    (Cycle.prove entries {main} {stack} program {entry} ticks {period - 1} bases infer checked observed)

sample : Verified bytes entries {main} {stack} program {entry} labels
    × ((fuel : ℕ) → Active (run program fuel (initial program {entry} {stack})))
    × Allows (compiler_source entries {main} {stack}) (λ _ _. false) (terminal_status running [])
sample = (Reference.verify (Reference.diverges certificate),
    certificate.refines.forever, certificate.refines.explains)
"""


REPLAY_MODULES = SIMULATION | reference.REFERENCE | {
    "RattleWasm.Link", "RattleWasm.Product",
    "RattleWasm.Packed", "RattleWasm.Command", "RattleWasm.File", "RattleWasm.Entry", "RattleWasm.Status",
    "RattleWasm.Fragment", "RattleWasm.Preview", "RattleWasm.Snapshot", "RattleWasm.Compute",
    "RattleWasm.Incremental", "RattleWasm.Dirty", "RattleWasm.Delta",
    "WasmCertificate", "RattleWasm.Placement", "RattleWasm.Replay", "RattleWasm.ReplayMir", "RattleWasm.Atomics",
    "RattleWasm.Instances", "RattleWasm.Abi", "RattleWasm.ReplayEvent", "RattleWasm.Serial", "RattleWasm.Divergence",
}


def validate_claim(theory, module, claim, modules, extra):
    required = {"aligned", "encoded", "checked", "observed", "certificate", "sample", "bounded", "stable"} | extra
    (theory / "Lib.antt").write_text(claim)
    report = check(theory, REPLAY_MODULES | modules, declared=True)
    missing = required - set(report["declared"]["WasmCertificate"])
    if missing:
        raise ValueError(f"missing replay checks for {module.name}: {sorted(missing)}")
    return report


def parse_outcome(parser, argv=None):
    parser.add_argument("--fuel", type=int, default=512, help="Wasm instruction budget (default 512)")
    parser.add_argument("--summarize", action="store_true",
                        help="use proved descending calls during exit or overflow replay")
    parser.add_argument("--refused-map", type=int, action="append", metavar="BYTES",
                        help="expect an oversized map_pages refusal in call order (repeatable)")
    parser.add_argument("--growth-bytes", type=int, metavar="BYTES",
                        help="check the cumulative bytes requested by memory.grow against MIR usage")
    parser.add_argument("--growth-budget", choices=("mir", "wasm"),
                        help="use the MIR ceiling (default) or round it once to whole Wasm pages")
    outcome = parser.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--expect", type=int, help="expected exit byte")
    outcome.add_argument("--overflow", action="store_true", help="expect a refused guest stack frame")
    outcome.add_argument("--cycle", type=int, nargs=2, metavar=("PREFIX", "PERIOD"),
                         help="prove silent divergence from a repeating pair of states (Wasm steps)")
    args = parser.parse_args(argv)
    if args.growth_budget and args.growth_bytes is None:
        parser.error("--growth-budget requires --growth-bytes")
    if args.refused_map or args.growth_bytes is not None:
        args.growth_budget = args.growth_budget or "mir"
        if args.expect is None or args.summarize:
            parser.error("--refused-map and --growth-bytes require --expect without --summarize")
        args.refused_map = args.refused_map or []
        args.growth_bytes = args.growth_bytes or 0
        if args.growth_bytes < 0 or args.growth_bytes % 65536:
            parser.error("--growth-bytes requires a nonnegative multiple of 65536")
        if any(not 0xffff0000 < n < 2**64 for n in args.refused_map):
            parser.error("--refused-map requires a u64 size above the runtime limit of 4294901760")
    if args.summarize and args.cycle:
        parser.error("--summarize requires --expect or --overflow")
    if args.cycle and (args.cycle[0] < 0 or args.cycle[1] <= 0 or sum(args.cycle) > args.fuel):
        parser.error("--cycle requires PREFIX >= 0, PERIOD > 0 and PREFIX + PERIOD <= --fuel")
    if args.fuel <= 0:
        parser.error("--fuel must be positive")
    if args.expect is not None and not 0 <= args.expect < 256:
        parser.error("--expect must be a byte")
    return args


@dataclass(frozen=True)
class Application:
    payload: bytes
    dependencies: tuple[bytes, ...] | None
    name: bytes
    count: int
    total: int | None
    fuel: int

    def ordered(self, projected):
        """Static block IDs follow native link order. Wasm addresses stay keyed by declaration ID."""
        rows = Declarations()
        for payload in (*self.dependencies, self.payload):
            for key, body in reference.declarations(payload):
                if key in rows:
                    raise ValueError("duplicate linked MIR declaration")
                rows[key] = body
        if not projected.items() <= rows.items():
            raise ValueError("a projected MIR declaration is missing or different in the local units")
        rows.locations.update(projected.locations)
        rows.sizes.update(projected.sizes)
        return rows


def extension_claim(claim, main, stack, declarations, outcome="exited", growth_budget=None, *, unit=None):
    """Preserve observations and inherit a linked main's contract if given its correctness."""
    theorem = {"exited": "linkable", "stack_overflow": "overflow", "diverges": "diverging"}[outcome]
    target = "Extension.Linkable"
    machine = "program launch"
    inherit = "linked"
    behavior = "Observation.behavior"
    observation = "Observation.Refines"
    mode = ""
    if growth_budget is not None:
        theorem = "growth"
        basis = page_basis(growth_budget)
        target = f"Extension.Metered {basis}"
        machine = "program page_mapper launch"
        inherit = "metered"
        behavior = "Refusal.behavior"
        observation = f"Refusal.Refines {basis}"
        mode = f"{basis} "
    elif not declarations:
        claim = "use RattleWasm.Observation\n" + claim
    source = f"(compiler_source entries {main} {stack})"
    if declarations or growth_budget is not None:
        source = f"(Statics.attach items {source})"
        proof = f"""subst (λ base. {target} (Statics.attach items base) {machine})
    (Reference.same_source entries {main} {stack} aligned)
    (Extension.{theorem} certificate refl (λ _. refl))"""
    else:
        proof = f"Extension.{theorem} certificate.refines refl (λ _. refl)"
    claim = "use RattleWasm.Extension\nuse RattleWasm.Contract\n" + claim + f"""
linkable : {target} {source} {machine}
linkable = {proof}

inherits {{κ μ}} : Contract.Inherits {{κ, μ}} {source} {main} ({behavior} {machine})
inherits = Contract.{inherit} {main} refl refl {mode}{machine} linkable
"""
    if unit is None:
        return claim
    return application_claim(claim, main, source, observation, behavior, machine, declarations, growth_budget, unit)


def equalities(count):
    return "(refl, " * count + "tt" + ")" * count


def application_claim(claim, main, source, observation, behavior, machine, declarations, growth_budget, unit):
    """Prove the same observation with the application's full function table in scope."""
    imports = "use RattleWasmReference.Application\nuse Rattle.encoding.specs.Checksum\n"
    if not declarations and growth_budget is None:
        imports += "use Rattle.mir.specs.Constants\n"
    rules = f"""{reference.UNFOLDING}{DECLARATION_RULES}
    Primitives.compact Primitives.short_byte_string Primitives.text Primitives.list_of Primitives.repeat
    File.read_file File.payload_of File.checksum_of Checksum.hash_of Checksum.lane_after Checksum.mix"""
    covers = equalities(unit.count)
    claim = imports + claim + f"""
abbrev application : Bytes
application = {reference.literal(unit.payload)}

read_application : Application.Read application
{rules}
read_application = refl

matches : Application.Checked application {reference.literal(unit.name)} {main} entries {source}
{rules}
matches = record {{
    read = read_application;
    distinct = refl;
    named = refl;
    entry = refl;
    functions = refl;
    present = tt;
    covered = {covers};
}}

application_observation : {observation} (Application.attached application {source}) {machine}
application_observation = linkable _ (Application.contains matches)
"""
    if unit.dependencies is None:
        return claim
    deps = ", ".join(map(reference.literal, unit.dependencies))
    claim = "use RattleWasmReference.Native\n" + claim + f"""
abbrev dependencies : List Bytes
dependencies = {f"[ {deps} ]" if deps else "[]"}

read_dependencies : Native.ReadAll dependencies
{rules}
read_dependencies = {equalities(len(unit.dependencies))}

included : Extension.Contains {source}.program (Native.program application dependencies)
{rules}
included = Native.contains application dependencies matches read_dependencies refl refl refl {covers}

native_observation : {observation} (Native.source application dependencies {source}) {machine}
native_observation = linkable _ included

native_inherits {{κ μ}} : Native.Inherits {{κ, μ}} application dependencies {main} ({behavior} {machine})
native_inherits = Native.inherit application dependencies inherits included
"""
    if unit.total is None:
        return claim
    basis = page_basis(growth_budget)
    if growth_budget is None:
        claim = "use RattleWasm.PageBudget\n" + claim
    return """from RattleBehavior.Behavior use Source
use RattleWasm.Pure
use RattleWasm.PureLinux
from RattleLinuxInputs.Inputs use Inputs, are_possible
""" + claim + f"""
types : Native.Typed application dependencies
{rules}
types = record {{
    each = Native.each [] (Native.crates application dependencies) {equalities(len(unit.dependencies) + 1)};
    agree = refl;
}}

verified : Native.Verified application dependencies {main} {unit.total}
{rules} types
verified = Native.verify application dependencies {main} {unit.total} {unit.fuel} types refl refl omega refl

kept : Contract.Every (Pure.promise {unit.total}) ({behavior} {machine})
kept = native_inherits (Pure.promise {unit.total}) verified.verdict

abbrev linux_source : Inputs → Source
linux_source = Native.launched application dependencies {main} {source}.config

linux_observation : (input : Inputs)
    → are_possible input ≡ true
    → {observation} (linux_source input) {machine}
linux_observation input ok body view =
    Native.observe application dependencies verified {source}.config {basis} refl input ok body
        (linkable _ (Native.in_linux application dependencies included) body view)

linux_inherits {{κ μ}} : Native.LinuxInherits {{κ, μ}} application dependencies {main} ({behavior} {machine})
linux_inherits = Native.inherit_linux application dependencies verified {source}.config
    {basis} ({behavior} {machine}) (λ _. refl) linux_observation

linux_kept : (input : Inputs)
    → are_possible input ≡ true
    → Contract.Every (PureLinux.total {unit.total} input) ({behavior} {machine})
linux_kept = linux_inherits (PureLinux.total {unit.total}) verified.for_linux
"""


def certify(candidate, module, stack, options, crate, inputs):
    """Use only the fresh build to propose the image. Check the exact supplied bytes."""
    parser = argparse.ArgumentParser(prog="wasm.sh verify-mir/recheck-mir",
                                     allow_abbrev=False, add_help=False)
    parser.add_argument("--check-unit", action="store_true",
                        help="also check the application's MIR function table against the replay")
    parser.add_argument("--link-units", action="store_true",
                        help="check the native link of all local MIR units, including --check-unit")
    parser.add_argument("--prove-total", type=int, metavar="BYTE",
                        help="prove a total pure MIR contract for the local crates, including --link-units")
    args = parse_outcome(parser, options)
    if args.prove_total is not None:
        if not 0 <= args.prove_total < 256:
            parser.error("--prove-total must be a byte")
        if args.cycle:
            parser.error("--prove-total is incompatible with divergence")
        args.link_units = True
    work = candidate.parent
    table, declarations = projected_tables((work / "witness").read_text())
    details = {
        "mir_execution_checked": True,
        "projected_functions": len(table),
        "fuel": args.fuel,
    }
    modules = set()
    required = set()
    expected = "overflow" if args.overflow else args.expect
    for kind, tag in DECLARATION_TAGS.items():
        count = sum(payload[4] == tag for payload in declarations.values())
        if count:
            details[f"projected_{kind}s"] = count
    unit = None
    if args.check_unit or args.link_units:
        app, deps = reference.units(crate, inputs, work)
        imports = tuple(map(reference.payload, deps)) if args.link_units else None
        unit = Application(reference.payload(app), imports, f"{crate}::main".encode(),
                           len(table), args.prove_total, args.fuel)
        modules.update({"RattleWasmReference.Application", "Rattle-codegen-specs.Formats.Unit",
                        "Rattle-encoding-specs.Checksum"})
        required.update({"read_application", "matches", "application_observation"})
        details["application_functions_checked"] = True
        if args.link_units:
            declarations = unit.ordered(declarations)
            modules.update({"RattleWasmReference.Native", "Rattle-codegen-specs.Program", "RattleGuarantees.Typed"})
            required.update({"read_dependencies", "included", "native_observation", "native_inherits"})
            details["linked_mir_units"] = [path.name for path in [*deps, app]]
            details["linked_declarations"] = len(declarations)
    if declarations:
        modules.update(STATIC_MODULES)
        required.update(STATIC_CHECKS)
    if args.growth_bytes is not None:
        claim = refusal_claim(candidate, table, stack, expected, args.refused_map,
                              growth=args.growth_bytes, growth_budget=args.growth_budget,
                              statics=declarations, budget=args.fuel, binary=module)
        modules.update(STATIC_MODULES)
        required.update(STATIC_CHECKS)
        modules.update({"RattleWasm.Refusal", "RattleWasm.Timeline", "RattleWasm.ReplayRange",
                        "RattleWasm.PageBudget"})
        required.update({"measured", "audited"})
        details["refused_map_bytes"] = args.refused_map
        details["memory_grow_bytes"] = args.growth_bytes
        details["growth_budget"] = args.growth_budget
    elif args.summarize:
        claim, helpers = summary_claim(candidate, table, stack, expected, statics=declarations,
                                       budget=args.fuel, binary=module)
        modules.update(SUMMARY_MODULES)
        modules.update(store_modules(helpers))
        required.add("summarized")
        details["recursive_helpers"] = helpers
    elif declarations:
        claim = static_claim(candidate, table, declarations, stack, expected, cycle=args.cycle,
                             budget=args.fuel, binary=module)
    elif args.cycle:
        claim = cycle_claim(candidate, table, stack, *args.cycle, binary=module)
    elif args.overflow:
        claim = overflow_claim(candidate, table, stack, budget=args.fuel, binary=module)
    else:
        claim = replay_claim(candidate, table, stack, expected, budget=args.fuel, binary=module)

    if args.cycle:
        prefix, period = args.cycle
        modules.add("RattleWasm.Cycle")
        details.update(outcome="diverges", prefix=prefix, period=period)
        summary = "silent divergence"
    elif args.overflow:
        if args.summarize:
            modules.add("RattleWasm.SummaryGuard")
        else:
            required.add("before_trap")
        modules.add("RattleWasm.Trap")
        details.update(outcome="stack_overflow")
        summary = "stack overflow"
    else:
        if not args.summarize:
            required.add("before_exit")
        details.update(outcome="exited", exit_status=args.expect)
        summary = f"exit {args.expect}"
        if args.growth_bytes is not None:
            summary += f", {args.growth_bytes} growth bytes ({args.growth_budget} budget)"
    if args.prove_total is not None:
        modules.update({"RattleWasm.Pure", "RattleWasm.PureRun", "RattleWasm.PureTrace", "RattleTypeCheck.Items",
                        "RattleWasm.StaticStart", "RattleWasm.PureLinux", "RattleWasm.InputArray",
                        "RattleWasm.InputImage", "RattleWasm.InputLoad", "RattleWasm.InputPlace",
                        "RattleLinuxInputs.Inputs", "RattleLinux.SystemCalls"})
        required.update({"types", "verified", "kept", "linux_observation", "linux_inherits", "linux_kept"})
        details["application_contract_checked"] = True
        details["conditional_linux_contract_transfer_checked"] = True
        details["linux_mir_execution_checked"] = True
        details["linux_mir_contract_checked"] = True
        details["total_return"] = args.prove_total
        summary += f", total MIR contract (return {args.prove_total})"
    claim = extension_claim(claim, next(iter(table)), stack, declarations, details["outcome"],
                            args.growth_budget, unit=unit)
    modules.update({"RattleWasm.Extension", "RattleWasm.Transport", "RattleWasm.Contract",
                    "RattleWasm.Silence", "RattleGuarantees.Guarantee", "RattleGuarantees.Verified"})
    required.update({"linkable", "inherits"})
    details["function_extensions_checked"] = True
    details["conditional_contract_transfer_checked"] = True
    theory = reference.prepare(work / "execution", linked=args.link_units)
    verdict = validate_claim(theory, candidate, claim, modules, required)
    return verdict, claim, details, summary
