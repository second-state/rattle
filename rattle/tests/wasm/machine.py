# SPDX-License-Identifier: Apache-2.0
"""Compare the i32 model with ordinary codegen and three WasmEdge execution modes."""

from pathlib import Path
import re
import subprocess
import sys
import tempfile

from certificates import ROOT
from finish import run_modes
from imports import module_imports

sys.path.insert(0, str(ROOT / "compiler/cli/wasm"))
from checker import MACHINE, check, project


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
PRELUDE = """from RattleLanguage.Syntax use add as plus, mul as times, sub as minus, wrapping
from RattleWasm.Execution use normal, outcome, proc_exit, trap
from RattleWasm.Machine use Store, launch, run
from RattleWasm.Memory use empty
from RattleWasm.Module use
    Image, add, block, br, br_if, call, code_section, const, defined, discard, end_block, eq,
    eqz, exit_host, global_get, global_set, if_then, local_get, local_set, local_tee, loop,
    lt_u, mul, ne, nop, otherwise, return, sub, unreachable
from RattleWasm.Scalar use ImplementsCall, addition, apply_helper, multiplication, subtraction
from std.Bool use false, true
from std.List use [], ◌∷◌
from std.Option use some
from std.Path use refl, ◌≡◌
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
        functions.append(f"defined {params} {locals_} {str(result).lower()} [ {', '.join(ops)} ]")
    if helpers.keys() != HELPERS.keys():
        raise ValueError("missing wrapping arithmetic helpers")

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
"""
    return text


def exercise(folder, x, stack, expected):
    source, module = folder / "loops.rt", folder / "loops.wasm"
    source.write_text(SOURCE.replace("INPUT", str(x)))
    subprocess.run(["./wasm.sh", source, module, "--stack-size", str(stack)], cwd=ROOT, check=True)
    check(project(folder, model(module, expected)),
          MACHINE | {"WasmCertificate", "RattleWasm.Scalar"})
    for mode, result in run_modes(module):
        log = result.stdout + result.stderr
        diagnostic = b"execution failed: unreachable" in log if expected == 134 else not log
        if result.returncode != expected or not diagnostic:
            raise SystemExit(f"unexpected {mode} outcome: {result}")
    print(f"Ordinary codegen, AnTT and WasmEdge agree for count({x}), stack {stack}, exit {expected}.")


if __name__ == "__main__":
    for case in [(7, 32, 42), (2, 32, 0), (7, 16, 134)]:
        with tempfile.TemporaryDirectory() as work:
            exercise(Path(work), *case)
