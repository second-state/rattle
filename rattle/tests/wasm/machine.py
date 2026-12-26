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

# WABT supplies the test inputs. Bind the re-encoded bodies to the actual
# code section, including the local declarations and all function indices.
PRELUDE = """from RattleDenotation.Program use Program
from RattleLanguage.Syntax use
    Ty, add as plus, constant, copy, lt as less_than, mul as times, ne as not_equal, sub as minus,
    u32, wrapping
from RattleWasm.Call use RefinesCall, refine
from RattleWasm.CallSite use RefinesSite, direct_call, from_local, immediate
from RattleWasm.CountCall use Call, example, linked, refine as refine_count
from RattleWasm.Execution use normal, outcome, proc_exit, trap
from RattleWasm.Guard use AtGuard, at, at_guard
from RattleWasm.Join use Arm, Implements, RefinesIf, join
from RattleWasm.Leaf use ArithmeticCall, wrapping_call
from RattleWasm.Locals use different, direct, inequality, less
from RattleWasm.Loop use Control, control
from RattleWasm.Machine use Store, after, alternative, launch, run, seek
from RattleWasm.Memory use empty
from RattleWasm.Module use
    Code, Image, add, block, br, br_if, call, code_section, const, defined, discard, end_block, eq,
    eqz, exit_host, global_get, global_set, if_then, local_get, local_set, local_tee, loop,
    lt_u, mul, ne, nop, otherwise, return, sub, unreachable
from RattleWasm.Scalar use ImplementsCall, addition, apply_helper, multiplication, subtraction
from native.Bool use ltb
from native.List use take
from std.Bool use false, true
from std.List use [], ◌∷◌
from std.Option use some
from std.Path use refl, ◌≡◌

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

{name}_guard : AtGuard program {index} {pc} 0 {dst} {rhs} {op} {test}
    {name}_arm (right {name}_arm) (rest {name}_arm)
{name}_guard = at_guard program {index} {pc} 0 {dst} {rhs}
    {{op = {op}}} {{k = {instruction}}} {{test = {test}}} {proof} omega
    {name}_arm (right {name}_arm) (rest {name}_arm) refl
    (record {{ end = refl; middle = refl; finish = refl }})
"""


def model(module, expected):
    if module_imports(module, "wasi_snapshot_preview1") != {"proc_exit"}:
        raise ValueError("unexpected host interface")
    wat = subprocess.check_output(["wasm2wat", "--no-debug-names", module], text=True)
    sections = subprocess.check_output(["wasm-objdump", "-h", module], text=True)
    # This fixture has no start section, data or other sections between export and code.
    first = int(re.search(r"Export start=\S+ end=(\S+)", sections)[1], 16)
    last = int(re.search(r"Code start=\S+ end=(\S+)", sections)[1], 16)
    section = ", ".join(map(str, module.read_bytes()[first:last]))
    entry = int(re.search(r'\(export "_start" \(func (\d+)\)\)', wat)[1])
    pages = int(re.search(r"\(memory \(;0;\) (\d+)\)", wat)[1])
    globals_ = list(map(int, re.findall(r"\(mut i32\) \(i32.const (\d+)\)", wat)))
    top, bottom = globals_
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

    end = {0: f"(normal {top})", 42: "(proc_exit 42)", 134: "trap"}[expected]
    text = PRELUDE + f"""
abbrev program : Image
program = [ {', '.join(functions)} ]

abbrev store : Store
store = record {{ globals = [ {top}, {bottom} ]; memory = empty {pages} }}

encoded : code_section program ≡ [ {section} ]
encoded = refl

executed : outcome (run program 512 (launch program store {entry})) ≡ some {end}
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
    text += guard("outer", count, loop, 2, 0, "not_equal", "different", "ne", "inequality")
    text += guard("inner", count, loop + 5, 3, 3, "less_than", "ltb", "lt_u", "less")
    # Each call site has two operand loads, a call, a tee and a set. Use the
    # actual five instructions at each position, including the callee index.
    text += f"""
abbrev increase : Arm
increase = record {{
  how = plus wrapping; tmp = 4; dst = 1; left = copy 1; right = copy 0;
  code = take 5 (at program {count} {loop + 10});
}}

site_add : Implements program increase
site_add = direct_call {{how = plus wrapping}} {{image = program}} {{index = {helpers["add"]}}}
    move_add direct 4 1 (from_local direct 1) (from_local direct 0)

abbrev triple : Arm
triple = record {{
  how = times wrapping; tmp = 5; dst = 1; left = copy 1; right = constant (Ty.int u32) 3;
  code = take 5 (at program {count} {loop + 16});
}}

site_mul : Implements program triple
site_mul = direct_call {{how = times wrapping}} {{image = program}} {{index = {helpers["mul"]}}}
    move_mul direct 5 1 (from_local direct 1) (immediate direct 3 omega)

inner_join : RefinesIf program {count} {loop + 5} 0 3 3 less_than ltb increase triple
    (at program {count} {loop + 22})
inner_join = join program {count} {loop + 5} 0 3 3 {{op = less_than}} {{test = ltb}}
    increase triple (at program {count} {loop + 22}) inner_guard site_add site_mul

site_sub : RefinesSite (minus wrapping) program direct 6 0 (copy 0) (constant (Ty.int u32) 1)
    (take 5 (at program {count} {loop + 22}))
site_sub = direct_call {{how = minus wrapping}} {{image = program}} {{index = {helpers["sub"]}}}
    move_sub direct 6 0 (from_local direct 0) (immediate direct 1 omega)

loop_control : Control program (at program {count} {loop - 2}) (at program {count} {loop})
    (at program {count} {loop + 27}) (right outer_arm) (rest outer_arm)
    (at program {count} {loop + 33})
loop_control = control program (at program {count} {loop - 2}) (at program {count} {loop})
    (at program {count} {loop + 27}) (right outer_arm) (rest outer_arm)
    (at program {count} {loop + 33}) refl refl refl refl refl

count_call : (p : Program) → Call program {count} (example p) 0
count_call = linked program {count} (refine_count program (record {{
  id = {count}; pc = {loop};
  start = at program {count} {loop - 2}; edge = at program {count} {loop + 27};
  stop = right outer_arm; jump = rest outer_arm; rest = at program {count} {loop + 33};
  plus = increase.code; times = triple.code; minus = take 5 (at program {count} {loop + 22});
  guard = outer_guard; control = loop_control; join = inner_join; decrement = site_sub;
}}) refl refl)
"""
    return text


def exercise(folder, x, stack, expected):
    source, module = folder / "loops.rt", folder / "loops.wasm"
    source.write_text(SOURCE.replace("INPUT", str(x)))
    subprocess.run(["./wasm.sh", source, module, "--stack-size", str(stack)], cwd=ROOT, check=True)
    check(project(folder, model(module, expected)), SCALAR | {"WasmCertificate"})
    for mode, result in run_modes(module):
        log = result.stdout + result.stderr
        diagnostic = b"execution failed: unreachable" in log if expected == 134 else not log
        if result.returncode != expected or not diagnostic:
            raise SystemExit(f"unexpected {mode} outcome: {result}")
    print(f"Ordinary codegen, AnTT and WasmEdge agree for count({x}), stack {stack}, exit {expected}.")


def reject_changed_site(before, after, lemma, *dependent):
    # All edits preserve the sample exit. Require the precise proof failure
    # and check its dependents, through the whole-function theorem.
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        source, module = folder / "loops.rt", folder / "loops.wasm"
        if SOURCE.count(before) != 1:
            raise ValueError(f"ambiguous change to {before}")
        source.write_text(SOURCE.replace("INPUT", "2").replace(before, after))
        subprocess.run(["./wasm.sh", source, module, "--stack-size", "32"], cwd=ROOT, check=True)
        theory = project(folder, model(module, 0))
        result = subprocess.run([ANTT, "report", "--no-cache", theory], stdout=subprocess.PIPE)
        report = json.loads(result.stdout)
        proof = next(m for m in report["modules"] if m["name"] == "WasmCertificate")
        # All other declarations, including the byte equality and the bounded
        # execution, must still check.
        failures = {d["name"]: (d["status"], [e["kind"] for e in d["errors"]],
                                d["depends_on_unadmitted"])
                    for d in proof["declaration_reports"] if d["status"] in ("rejected", "skipped")}
        expected = {lemma: ("rejected", ["TypeMismatch"], [])}
        for parent, child in zip((lemma, *dependent), dependent):
            expected[child] = ("skipped", ["DependsOnUnadmitted"], [parent])
        if (result.returncode != 1 or report["verdict"] != "rejected:user"
                or report["sums"]["not_admitted"] != len(expected) or failures != expected):
            raise SystemExit(f"expected {expected}, got {failures}")
        print(f"AnTT rejected {after} at {lemma} despite the matching sample exit.")


if __name__ == "__main__":
    for case in [(7, 32, 42), (2, 32, 0), (0, 32, 0), (7, 16, 134)]:
        with tempfile.TemporaryDirectory() as work:
            exercise(Path(work), *case)
    reject_changed_site("x < 3", "x < 4", "inner_guard", "inner_join", "count_call")
    reject_changed_site("wrapping_mul(3)", "wrapping_mul(4)", "site_mul", "inner_join", "count_call")
    reject_changed_site("wrapping_sub(1)", "wrapping_sub(2)", "site_sub", "count_call")
    reject_changed_site("total = 1u32", "total = 2u32", "count_call")
