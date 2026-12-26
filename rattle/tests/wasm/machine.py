# SPDX-License-Identifier: Apache-2.0
"""Compare the i32 model with ordinary codegen and three WasmEdge execution modes."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from certificates import ROOT
from finish import run_modes
from imports import module_imports

sys.path.insert(0, str(ROOT / "compiler/cli/wasm"))
from checker import ANTT, SCALAR, check, project


SOURCE = """fn count(mut x: u32) -> u32 {
    let mut total = 1u32;
    while x != 0 {
        if x < 3 {
            total = total.wrapping_add(x);
        } else {
            total = total.wrapping_mul(3);
        }
        x = x.wrapping_sub(1);
    }
    total
}

fn main() -> u8 {
    if count(INPUT) == 246 { 42 } else { 0 }
}
"""

# WABT proposes the image. AnTT re-encodes the entire file from that image
# and checks the caller and callee against the same build's packed MIR.
PRELUDE = """from RattleBehavior.Behavior use Allows
from RattleDenotation.Program use Program
from RattleLanguage.Syntax use
    Ty, add as plus, constant, copy, lt as less_than, mul as times, ne as not_equal, sub as minus,
    u32, wrapping
from RattleWasm.Call use RefinesCall, refine
from RattleWasm.CallSite use RefinesSite, direct_call, from_local, immediate
from RattleWasm.Command use initial, prove, short, source
from RattleWasm.Count use Names, increase as add_arm, layout, triple as mul_arm
from RattleWasm.CountCall use Call, cost, function as count_function, refine as refine_count
from RattleWasm.Entry use Test, entry as entry_function
from RattleWasm.Execution use Gives, exit_of, normal, outcome, proc_exit, trap
from RattleWasm.File use Certificate, binary
from RattleWasm.Guard use AtGuard, at, at_guard
from RattleWasm.Join use Arm, Implements, RefinesIf, join
from RattleWasm.Leaf use ArithmeticCall, function as helper, wrapping_call
from RattleWasm.Locals use different, inequality, less
from RattleWasm.Loop use Control, control
from RattleWasm.Machine use after, alternative, run, seek
from RattleWasm.Module use
    Bytes, Code, Image, add, block, br, call, const, defined, end_block, eq,
    exit_host, global_get, global_set, if_then, local_get, local_set, local_tee, loop,
    lt_u, mul, ne, otherwise, return, sub, unreachable
from RattleWasm.Packed use Table, lookup, projected
from RattleWasm.Scalar use ImplementsCall, addition, apply_helper, multiplication, subtraction
from RattleWasm.Status use Linked
from RattleWasm.Termination use terminal
from native.Bool use ltb
from native.List use take
from std.Bool use false, true
from std.List use List, [], ◌∷◌
from std.Option use some
from std.Path use refl, subst, sym, ◌≡◌

abbrev right : Code → Code
right code = elim (seek true 0 code) [ alternative arm ↦ arm | _ ↦ [] ]

abbrev rest : Code → Code
rest code = elim (seek false 0 code) [ after tail ↦ tail | _ ↦ [] ]
"""

HELPERS = {"add": ("plus", "addition"), "mul": ("times", "multiplication"),
           "sub": ("minus", "subtraction")}


def instruction(line):
    words = line.split()
    op = words[0].removeprefix("i32.").replace(".", "_")
    op = {"if": "if_then", "else": "otherwise", "end": "end_block", "drop": "discard"}.get(op, op)
    if len(words) == 1:
        return op
    return f"{op} {int(words[1]) % 2**32}"


def guard(name, index, pc, dst, rhs, op, test, instruction, proof):
    # Only the instruction position comes from the disassembly. The expected
    # operands, operator and local bindings are independent of its contents.
    return f"""
abbrev {name}_arm : Code
{name}_arm = at program {index} {pc + 5}

{name}_guard : AtGuard program layout {index} {pc} 0 {dst} {rhs} {op} {test}
    {name}_arm (right {name}_arm) (rest {name}_arm)
{name}_guard = at_guard program layout {index} {pc} 0 {dst} {rhs}
    {{op = {op}}} {{k = {instruction}}} {{test = {test}}} {proof} omega
    {name}_arm (right {name}_arm) (rest {name}_arm) refl
    (record {{ end = refl; middle = refl; finish = refl }})
"""


def projection(output):
    """Only numeric data from the compiler can enter a proof."""
    table = {}
    for line in output.splitlines():
        row = json.loads(line)
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError("invalid MIR projection row")
        key, payload = row
        if type(key) is not int or not 0 <= key < 2**64 or key in table:
            raise ValueError("invalid or duplicate MIR item ID")
        if (not isinstance(payload, list) or not 4 <= len(payload) <= 4096
                or any(type(b) is not int or not 0 <= b < 256 for b in payload)):
            raise ValueError("invalid packed MIR")
        table[key] = bytes(payload)
    return table


def mir_table(table, x):
    # Discovery order supplies candidates only. The actual calls in the
    # decoded root must target precisely these IDs in these positions.
    main, root, add, mul, sub = table
    entries = ",\n    ".join(f"({key}, [ {', '.join(map(str, data))} ])"
                             for key, data in table.items())
    text = f"""
abbrev entries : Table
entries = [ {entries} ]

abbrev test : Test
test = record {{
    input = {x}; target = 246; hit = 42; miss = 0;
    argument = omega; limit = omega; on_hit = omega; on_miss = omega;
}}

mir_main : lookup entries {main} ≡ some (entry_function test {root})
mir_main = refl

abbrev names : Names
names = record {{ plus = {add}; times = {mul}; minus = {sub} }}

mir_root : lookup entries {root} ≡ some (count_function names)
mir_root = refl
"""
    for op, (mir, _) in HELPERS.items():
        text += f"""
mir_{op} : lookup entries names.{mir} ≡ some (helper ({mir} wrapping) (Ty.int u32))
mir_{op} = refl
"""
    return text


def model(module, table, x, stack, expected):
    if module_imports(module, "wasi_snapshot_preview1") != {"proc_exit"}:
        raise ValueError("unexpected host interface")
    wat = subprocess.check_output(["wasm2wat", "--no-debug-names", module], text=True)
    payload = ", ".join(map(str, module.read_bytes()))
    entry = int(re.search(r'\(export "_start" \(func (\d+)\)\)', wat)[1])
    functions = ["exit_host"]
    names = subprocess.check_output(["wasm-objdump", "-x", "-j", "Function", module], text=True)
    count = int(re.search(r"func\[(\d+)\] .*<loops::count>", names)[1])
    loop = None
    helpers = {op: int(index) for index, op in re.findall(
        r"func\[(\d+)\] .*::impl-u32::wrapping_(add|sub|mul)>", names)}
    for header, body in re.findall(r"^  \(func (.+)\n((?:    .*\n)+)", wat, re.MULTILINE):
        if "i64" in header or "f32" in header or "f64" in header:
            raise ValueError("expected i32 functions")
        result = "(result i32)" in header
        params = header.count("i32") - result
        lines = [line.partition(";;")[0].strip().rstrip(")") for line in body.splitlines()]
        locals_ = lines.pop(0).count("i32") if lines[0].startswith("(local ") else 0
        ops = [instruction(line) for line in lines]
        if len(functions) == count:
            loop = ops.index("loop") + 1
        functions.append(f"defined {params} {locals_} {str(result).lower()} [ {', '.join(ops)} ]")
    if helpers.keys() != HELPERS.keys() or loop is None:
        raise ValueError("missing loop or wrapping arithmetic helpers")

    labels = ["proc_exit", *re.findall(r"func\[\d+\] .*<(.+)>", names)]
    symbols = ", ".join(f"[ {', '.join(map(str, label.encode()))} ]" for label in labels)
    end = {0: f"(normal {1024 + stack})", 42: "(proc_exit 42)", 134: "trap"}[expected]
    main, root, *_ = table
    fuel = 34 * x + 79
    text = PRELUDE + mir_table(table, x) + f"""
abbrev program : Image
program = [ {', '.join(functions)} ]

abbrev bytes : Bytes
bytes = [ {payload} ]

abbrev labels : List Bytes
labels = [ {symbols} ]

encoded : binary program {entry} {stack} labels ≡ some bytes
encoded = refl

linked : Linked program {entry} {count} test
linked = record {{ exit = refl; main = refl; finish = refl; start_at = refl }}

executed : outcome (run program {fuel} (initial program {entry} {stack})) ≡ some {end}
executed = refl
"""
    for op, (mir, proof) in HELPERS.items():
        index = helpers[op]
        text += f"""
check_{op} : ImplementsCall ({mir} wrapping) program {index}
check_{op} = apply_helper {{op = {mir} wrapping}} {proof} program {index} refl

function_{op} : ArithmeticCall ({mir} wrapping) program {index}
function_{op} = wrapping_call {{op = {mir} wrapping}} {proof} refl program {index} refl

move_{op} : RefinesCall ({mir} wrapping) program {index}
move_{op} = refine {{op = {mir} wrapping}} {{image = program}} {{index = {index}}} function_{op}
"""
    text += guard("outer", count, loop, 3, 0, "not_equal", "different", "ne", "inequality")
    text += guard("inner", count, loop + 5, 4, 3, "less_than", "ltb", "lt_u", "less")
    # Each call site has two operand loads, a call, a tee and a set. Use the
    # actual five instructions at each position, including the callee index.
    text += f"""
abbrev increase : Arm
increase = add_arm (take 5 (at program {count} {loop + 10}))

site_add : Implements program layout increase
site_add = direct_call {{how = plus wrapping}} {{image = program}} {{index = {helpers["add"]}}}
    move_add layout 5 2 (from_local layout 2) (from_local layout 0)

abbrev triple : Arm
triple = mul_arm (take 5 (at program {count} {loop + 16}))

site_mul : Implements program layout triple
site_mul = direct_call {{how = times wrapping}} {{image = program}} {{index = {helpers["mul"]}}}
    move_mul layout 6 2 (from_local layout 2) (immediate layout 3 omega)

inner_join : RefinesIf program layout {count} {loop + 5} 0 4 3 less_than ltb increase triple
    (at program {count} {loop + 22})
inner_join = join program layout {count} {loop + 5} 0 4 3 {{op = less_than}} {{test = ltb}}
    increase triple (at program {count} {loop + 22}) inner_guard site_add site_mul

site_sub : RefinesSite (minus wrapping) program layout 7 0 (copy 0) (constant (Ty.int u32) 1)
    (take 5 (at program {count} {loop + 22}))
site_sub = direct_call {{how = minus wrapping}} {{image = program}} {{index = {helpers["sub"]}}}
    move_sub layout 7 0 (from_local layout 0) (immediate layout 1 omega)

loop_control : Control program (at program {count} {loop - 2}) (at program {count} {loop})
    (at program {count} {loop + 27}) (right outer_arm) (rest outer_arm)
    (at program {count} {loop + 33})
loop_control = control program (at program {count} {loop - 2}) (at program {count} {loop})
    (at program {count} {loop + 27}) (right outer_arm) (rest outer_arm)
    (at program {count} {loop + 33}) refl refl refl refl refl

count_call : (p : Program) → Call program {count} (projected entries p) {root}
count_call p = refine_count program (record {{
  id = {count}; pc = {loop};
  start = at program {count} {loop - 2}; edge = at program {count} {loop + 27};
  stop = right outer_arm; jump = rest outer_arm; rest = at program {count} {loop + 33};
  plus = increase.code; times = triple.code; minus = take 5 (at program {count} {loop + 22});
  guard = outer_guard; control = loop_control; join = inner_join; decrement = site_sub;
}}) refl refl (projected entries p) (record {{
    names = names; addition = mir_add; multiplication = mir_mul; subtraction = mir_sub;
}}) {root} mir_root
"""
    if stack >= 32:
        text += f"""
certificate : Certificate bytes entries {main} {stack} program {entry} {fuel} labels
certificate = record {{
  emitted = encoded;
  refines = prove entries {main} {root} {stack} program {entry} {count} test cost
      omega omega mir_main linked (count_call (source entries {main} {stack}).program);
}}

sample : Allows (source entries {main} {stack}) (λ _ _. false) (terminal {expected} [])
sample = certificate.refines.all_exits {fuel} {expected}
    (exit_of (run program {fuel} (initial program {entry} {stack})) {expected} (subst (λ end. Gives end {expected}) (sym executed) refl))
"""
    else:
        # The callee has eight additional locals. Its frame setup takes
        # the first thirteen instructions and saves the pointer in slot 8.
        text += f"""
guard_trap : outcome (run program 21 (initial program {entry} {stack})) ≡ some trap
guard_trap = short program {entry} {count} {stack} test linked 8 8 (at program {count} 13) refl omega
"""
    return text


def build(folder, text, stack):
    source, module = folder / "loops.rt", folder / "loops.wasm"
    source.write_text(text)
    options = ["--stack-size", str(stack)]
    output = subprocess.check_output(["./wasm.sh", source, module, *options, "--project-mir", "main"],
                                     cwd=ROOT, text=True)
    table = projection(output)
    if len(table) != 5:
        raise ValueError("expected main, count and its three callees")
    return module, table


def exercise(folder, x, stack, expected):
    module, table = build(folder, SOURCE.replace("INPUT", str(x)), stack)
    ordinary = folder / "ordinary.wasm"
    output = subprocess.check_output(["./wasm.sh", folder / "loops.rt", ordinary,
                                      "--stack-size", str(stack)], cwd=ROOT)
    if output or ordinary.read_bytes() != module.read_bytes():
        raise SystemExit("projecting MIR changed ordinary codegen")
    check(project(folder, model(module, table, x, stack, expected)), SCALAR | {"WasmCertificate"})
    for mode, result in run_modes(module):
        log = result.stdout + result.stderr
        diagnostic = b"execution failed: unreachable" in log if expected == 134 else not log
        if result.returncode != expected or not diagnostic:
            raise SystemExit(f"unexpected {mode} outcome: {result}")
    print(f"Ordinary codegen, AnTT and WasmEdge agree for count({x}), stack {stack}, exit {expected}.")
    return module, table


def reject(module, table, change, lemma, *dependent):
    # Bounded execution must still check. Require the exact failure and
    # every skipped dependent up through the observable behavior.
    with tempfile.TemporaryDirectory() as work:
        theory = project(Path(work), model(module, table, 2, 32, 0))
        result = subprocess.run([ANTT, "report", "--no-cache", theory], stdout=subprocess.PIPE)
        report = json.loads(result.stdout)
        proof = next(m for m in report["modules"] if m["name"] == "WasmCertificate")
        failures = {d["name"]: (d["status"], [e["kind"] for e in d["errors"]],
                                d["depends_on_unadmitted"])
                    for d in proof["declaration_reports"] if d["status"] in ("rejected", "skipped")}
        dependent = (*dependent, "certificate", "sample")
        expected = {lemma: ("rejected", ["TypeMismatch"], [])}
        for parent, child in zip((lemma, *dependent), dependent):
            expected[child] = ("skipped", ["DependsOnUnadmitted"], [parent])
        if (result.returncode != 1 or report["verdict"] != "rejected:user"
                or report["sums"]["not_admitted"] != len(expected) or failures != expected):
            raise SystemExit(f"expected {expected}, got {failures}")
        print(f"AnTT rejected {change} at {lemma} despite the matching sample exit.")


def reject_changed_site(module, table, before, after, lemma, *dependent):
    # Each source edit preserves the sample exit. Cross the two builds
    # to isolate the MIR check from the instruction proof and vice versa.
    with tempfile.TemporaryDirectory() as work:
        if SOURCE.count(before) != 1:
            raise ValueError(f"ambiguous change to {before}")
        changed = SOURCE.replace("INPUT", "2").replace(before, after)
        other, mir = build(Path(work), changed, 32)
        reject(other, table, f"Wasm for {after}", lemma, *dependent)
        if lemma == "linked":
            reject(module, mir, f"MIR for {after}", "mir_main")
        else:
            reject(module, mir, f"MIR for {after}", "mir_root", "count_call")


def reject_changed_mir(module, table):
    main, root, add, mul, sub = table
    # Keep the byte lengths and syntax valid. Even an unused variable or
    # an internal type term must match before the call theorem is usable.
    for key, before, after, change, lemma in [
        (main, root.to_bytes(8, "little"), add.to_bytes(8, "little"), "main callee", "mir_main"),
        (root, add.to_bytes(8, "little"), mul.to_bytes(8, "little"), "call target", "mir_root"),
        (root, bytes([5, 5, 2, 6, 2]), bytes([4, 5, 2, 6, 2]), "scratch local", "mir_root"),
        (add, bytes([0, 6, 2, 3, 4]), bytes([0, 6, 0, 3, 4]), "type term", "mir_add"),
        (sub, bytes([2, 2, 1, 1, 6]), bytes([2, 2, 0, 1, 6]), "operator", "mir_sub"),
    ]:
        if table[key].count(before) != 1:
            raise ValueError(f"ambiguous MIR change to {change}")
        changed = {**table, key: table[key].replace(before, after)}
        dependent = () if key == main else ("count_call",)
        reject(module, changed, change, lemma, *dependent)


def reject_changed_file(module, table):
    with tempfile.TemporaryDirectory() as work:
        other = Path(work) / "changed.wasm"
        body = module.read_bytes()
        # A larger memory and an empty custom section preserve every
        # instruction. Changing finish's unused tee preserves the exit too.
        for before, after, change, lemma in [
            (b"\x05\x03\x01\x00\x01", b"\x05\x03\x01\x00\x02", "memory size", "encoded"),
            (b"\x22\x02\x10\x00", b"\x22\x01\x10\x00", "finish", "linked"),
        ]:
            if body.count(before) != 1:
                raise ValueError(f"ambiguous change to {change}")
            other.write_bytes(body.replace(before, after))
            reject(other, table, change, lemma)
        other.write_bytes(body + b"\x00\x01\x00")
        reject(other, table, "extra custom section", "encoded")


def check_options(folder, table):
    source, output = folder / "loops.rt", folder / "failed.wasm"
    for args, message in [
        ([source, output, "--project-mir"], "needs a function's name"),
        ([source, output, "--project-mir", "count", "--project-mir", "main"], "allowed once"),
        ([source, output, "--project-mir", "missing"], "no function"),
        (["verify-mir", source, output], "unsupported MIR"),
    ]:
        result = subprocess.run(["./wasm.sh", *args], cwd=ROOT, capture_output=True, text=True)
        if not result.returncode or message not in result.stderr or result.stdout or output.exists():
            raise SystemExit(f"unexpected result for {args}: {result}")
    # The caller should reach exactly the functions in the callee projection.
    rows = subprocess.check_output(["./wasm.sh", source, folder / "count.wasm",
                                    "--project-mir", "count"], cwd=ROOT, text=True)
    if list(projection(rows).items()) != list(table.items())[1:]:
        raise SystemExit("projecting main did not reach count and its three helpers")


if __name__ == "__main__":
    for case in [(7, 32, 42), (0, 32, 0), (24, 65536, 0), (7, 0, 134), (7, 16, 134)]:
        with tempfile.TemporaryDirectory() as work:
            exercise(Path(work), *case)
    with tempfile.TemporaryDirectory() as work:
        baseline = exercise(Path(work), 2, 32, 0)
        check_options(Path(work), baseline[1])
        reject_changed_site(*baseline, "x < 3", "x < 4", "inner_guard", "inner_join", "count_call")
        reject_changed_site(*baseline, "wrapping_mul(3)", "wrapping_mul(4)",
                            "site_mul", "inner_join", "count_call")
        reject_changed_site(*baseline, "wrapping_sub(1)", "wrapping_sub(2)", "site_sub", "count_call")
        reject_changed_site(*baseline, "total = 1u32", "total = 2u32", "count_call")
        reject_changed_site(*baseline, "== 246", "== 247", "linked")
        reject_changed_mir(*baseline)
        reject_changed_file(*baseline)
