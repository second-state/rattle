# SPDX-License-Identifier: Apache-2.0
"""Compare the machine model with ordinary codegen and three WasmEdge execution modes."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from certificates import ROOT, build as verify_module
from finish import build_host, mode_commands, run_modes

sys.path.insert(0, str(ROOT / "compiler/cli/wasm"))
from checker import SCALAR, check
from execution import (STATIC_CHECKS, STATIC_MODULES, SUMMARY_MODULES, command_input, cycle_claim, disassemble,
                       extension_claim, overflow_claim, projected_tables, projection, refusal_claim, replay_claim,
                       static_claim, store_modules, summary_claim, validate_claim)
import reference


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
    if CONDITION
}
"""


DYNAMIC_POINTER_SOURCE = """
fn main() -> u8 {
    let mut bytes = [0u8; 8];
    let base = 1usize;
    let delta = 1usize;
    let next = base + delta;
    bytes[next] = 42;
    bytes[next]
}
"""

TREE_SOURCE = Path(__file__).with_name("replay_tree.rt").read_text()


# WABT proposes the image. AnTT re-encodes the entire file from that image
# and checks the caller and callee against the same build's packed MIR.
PRELUDE = reference.IMPORTS + """from RattleBehavior.Behavior use Allows
from RattleDenotation.Program use Program
from RattleLanguage.Syntax use
    Ty, add as plus, constant, copy, eq as equal, lt as less_than, mul as times, ne as not_equal, sub as minus,
    u32, wrapping
from RattleWasm.Call use RefinesCall, refine
from RattleWasm.CallSite use RefinesSite, direct_call, from_local, immediate
from RattleWasm.Command use budget, initial, prove, short, source
from RattleWasm.Count use Names, increase as add_arm, layout, triple as mul_arm
from RattleWasm.CountCall use Call, cost, function as count_function, refine as refine_count
from RattleWasm.Entry use Test, direct, early, entry as entry_function, joined
from RattleWasm.Execution use Gives, exit_of, normal, outcome, proc_exit, trap
from RattleWasm.File use binary
from RattleWasm.Guard use AtGuard, at, at_guard
from RattleWasm.Join use Arm, Implements, RefinesIf, join
from RattleWasm.Leaf use ArithmeticCall, function as helper, wrapping_call
from RattleWasm.Locals use different, equality, inequality, less
from RattleWasm.Loop use Control, control
from RattleWasm.Machine use after, alternative, run, seek
from RattleWasm.Module use
    Bytes, Code, Image, add, block, br, call, const, defined, end_block, eq,
    exit_host, global_get, global_set, if_then, local_get, local_set, local_tee, loop,
    lt_u, mul, ne, otherwise, return, sub, unreachable
from RattleWasm.Packed use lookup, projected
from RattleWasm.Scalar use ImplementsCall, addition, apply_helper, multiplication, subtraction
from RattleWasm.Stages use Inputs, binary as pair_args, one, two, unary
from RattleWasm.Status use Linked
from RattleWasm.Termination use terminal
use RattleWasmReference as Reference
from RattleWasmReference use Certificate, Verified, certify, source as compiler_source
from native.Bool use eqb, ltb
from native.List use take
from std.Bool use false, true
from std.List use List, [], ◌∷◌
from std.Option use none, some
from std.Path use refl, subst, sym, ◌≡◌

abbrev right : Code → Code
right code = elim (seek true 0 code) [ alternative arm ↦ arm | _ ↦ [] ]

abbrev rest : Code → Code
rest code = elim (seek false 0 code) [ after tail ↦ tail | _ ↦ [] ]
"""

HELPERS = {"add": ("plus", "addition"), "mul": ("times", "multiplication"),
           "sub": ("minus", "subtraction")}
COMPARISONS = {"==": ("equal", "eq", "eqb", "equality"),
               "!=": ("not_equal", "ne", "different", "inequality"),
               "<": ("less_than", "lt_u", "ltb", "less")}


@dataclass(frozen=True)
class Caller:
    stages: tuple[tuple[str, int | None], ...] = ()
    comparison: str = "=="
    target: int = 246
    hit: int = 42
    miss: int = 0
    returns: str = "joined"

    def expression(self, x):
        term = f"count({x})"
        for op, rhs in self.stages:
            term = f"count({term})" if op == "count" else f"{term}.wrapping_{op}({rhs})"
        return term

    def source(self, x):
        condition = f"{self.expression(x)} {self.comparison} {self.target}"
        arms = {"joined": f"{{ {self.hit} }} else {{ {self.miss} }}",
                "direct": f"{{ return {self.hit}; }} else {{ return {self.miss}; }}",
                "early": f"{{ return {self.hit}; }}\n    {self.miss}"}
        return SOURCE.replace("CONDITION", f"{condition} {arms[self.returns]}")

    def evidence(self, table, count, helpers):
        # Direct callees of main precede any remaining helpers reached via count.
        _, root, *ids = table
        order = dict.fromkeys([op for op, _ in self.stages if op != "count"] + list(HELPERS))
        names = dict(zip(order, ids, strict=True))
        stages, rules = [], []
        for op, rhs in self.stages:
            if op == "count":
                key, index, kind = root, count, "unary cost"
                rule = f"one p program {key} {index} cost (count_call p)"
            else:
                key, index, kind = names[op], helpers[op], f"pair_args {rhs} omega"
                rule = (f"two p program {key} {index} {rhs} omega "
                        f"({HELPERS[op][0]} wrapping) mir_{op} move_{op}")
            stages.append(f"record {{ id = {key}; index = {index}; kind = {kind} }}")
            rules.append(rule)
        proof = "tt"
        for rule in reversed(rules):
            proof = f"({rule}, {proof})"
        sequence = "[ " + ", ".join(stages) + " ]" if stages else "[]"
        return names, sequence, proof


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


def mir_table(table, x, caller, names, stages):
    # Discovery order supplies candidates only. The actual calls in the
    # decoded root must target precisely these IDs in these positions.
    main, root, *_ = table
    op, instruction, predicate, comparison = COMPARISONS[caller.comparison]
    text = reference.alignment(table) + f"""
abbrev test : Test
test = record {{
    stages = {stages}; returns = {caller.returns};
    comparison = record {{ op = {op}; instruction = {instruction}; test = {predicate}; proof = {comparison} }};
    input = {x}; target = {caller.target}; hit = {caller.hit}; miss = {caller.miss};
    argument = omega; limit = omega; on_hit = omega; on_miss = omega;
}}

mir_main : lookup entries {main} ≡ some (entry_function test {root})
mir_main = refl

abbrev names : Names
names = record {{ plus = {names["add"]}; times = {names["mul"]}; minus = {names["sub"]} }}

mir_root : lookup entries {root} ≡ some (count_function names)
mir_root = refl
"""
    for op, (mir, _) in HELPERS.items():
        text += f"""
mir_{op} : lookup entries names.{mir} ≡ some (helper ({mir} wrapping) (Ty.int u32))
mir_{op} = refl
"""
    return text


def model(module, table, x, stack, expected, caller=Caller(), exact_steps=None):
    entry, functions, symbols, names, bodies, _ = disassemble(module)
    payload = ", ".join(map(str, module.read_bytes()))
    count = int(re.search(r"func\[(\d+)\] .*<loops::count>", names)[1])
    loop = None
    helpers = {op: int(index) for index, op in re.findall(
        r"func\[(\d+)\] .*::impl-u32::wrapping_(add|sub|mul)>", names)}
    if count in bodies:
        loop = bodies[count].index("loop") + 1
    if helpers.keys() != HELPERS.keys() or loop is None:
        raise ValueError("missing loop or wrapping arithmetic helpers")

    end = f"(proc_exit {expected})" if expected else f"(normal {1024 + stack})"
    if stack < 32:
        end = "trap"
    main, root, *_ = table
    # This independent evaluation uses a fixed allowance for chained
    # examples. The proof derives its own bound from the actual call results.
    fuel = exact_steps or (1024 if caller.stages else 34 * x + 79)
    ids, stages, rules = caller.evidence(table, count, helpers)
    text = PRELUDE + mir_table(table, x, caller, ids, stages) + f"""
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
    if exact_steps is not None:
        text += f"""
before_exit : outcome (run program {fuel - 1} (initial program {entry} {stack})) ≡ none
before_exit = refl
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
certificate : (ns : Inputs test.stages) ×
    Certificate bytes entries {main} {stack} program {entry} (budget test cost ns) labels
certificate =
    let p = (source entries {main} {stack}).program in
    let checked = prove entries {main} {root} {stack} program {entry} {count} test cost
        omega omega mir_main linked (count_call p) {rules} in
    (checked.0, certify aligned (record {{ emitted = encoded; refines = checked.1 }}))

sample : Verified bytes entries {main} {stack} program {entry} labels
    × Allows (compiler_source entries {main} {stack}) (λ _ _. false) (terminal {expected} [])
sample = (Reference.verify (Reference.returns certificate.1),
    certificate.1.refines.all_exits {fuel} {expected}
    (exit_of (run program {fuel} (initial program {entry} {stack})) {expected} (subst (λ end. Gives end {expected}) (sym executed) refl)))
"""
    else:
        # The callee has eight additional locals. Its frame setup takes
        # the first thirteen instructions and saves the pointer in slot 8.
        text += f"""
guard_trap : outcome (run program 21 (initial program {entry} {stack})) ≡ some trap
guard_trap = short program {entry} {count} {stack} test linked 8 8 (at program {count} 13) refl omega
"""
    return text


def compile_tables(source, module, stack):
    output = subprocess.check_output(
        ["./wasm.sh", source, module, "--stack-size", str(stack), "--project-mir", "main"],
        cwd=ROOT, text=True)
    return projected_tables(output)


def compile_projected(source, module, stack):
    table, statics = compile_tables(source, module, stack)
    if statics:
        raise ValueError(f"unexpected declaration in {source}")
    return table


def build(folder, text, stack, *, name="loops", functions=5):
    source, module = folder / f"{name}.rt", folder / f"{name}.wasm"
    source.write_text(text)
    table = compile_projected(source, module, stack)
    if len(table) != functions:
        raise ValueError(f"expected {functions} reachable functions for {name}")
    return module, table


def check_ordinary(module, stack, source=None):
    ordinary = module.with_name("ordinary.wasm")
    output = subprocess.check_output(["./wasm.sh", source or module.with_suffix(".rt"), ordinary,
                                      "--stack-size", str(stack)], cwd=ROOT)
    if output or ordinary.read_bytes() != module.read_bytes():
        raise SystemExit("projecting MIR changed ordinary codegen")


def check_modes(module, expected, *, trap):
    for mode, result in run_modes(module):
        log = result.stdout + result.stderr
        diagnostic = b"execution failed: unreachable" in log if trap else not log
        if result.returncode != expected or not diagnostic:
            raise SystemExit(f"unexpected {mode} outcome: {result}")


def check_claim(theory, module, stack, claim, modules, extra, source):
    validate_claim(theory, module, claim, modules, extra)
    check_ordinary(module, stack, source)


def verify_statics(theory, module, table, statics, stack, expected, *, cycle=None, budget=512, source=None):
    claim = static_claim(module, table, statics, stack, expected, cycle=cycle, budget=budget)
    if cycle:
        check_claim(theory, module, stack, claim, STATIC_MODULES | {"RattleWasm.Cycle"}, STATIC_CHECKS, source)
        check_silence(module, source, *cycle)
        return
    overflow = expected == "overflow"
    modules = STATIC_MODULES | ({"RattleWasm.Trap"} if overflow else set())
    required = STATIC_CHECKS | {"before_trap" if overflow else "before_exit"}
    check_claim(theory, module, stack, claim, modules, required, source)
    check_modes(module, 134 if overflow else expected, trap=overflow)
    status = "stack overflow" if overflow else f"exit {expected}"
    print(f"AnTT and WasmEdge agree for {source.stem if source else module.stem}, "
          f"{len(statics)} declaration(s), stack {stack}, {status}.")


def verify_replay(theory, module, table, stack, expected, *, budget=512, exact=None,
                  pinned=False, source=None):
    overflow = expected == "overflow"
    if overflow:
        claim = overflow_claim(module, table, stack, budget=budget)
    else:
        claim = replay_claim(module, table, stack, expected, budget=budget)
    required = {"before_trap" if overflow else "before_exit", "timeline"}
    status = "Status.overflowed" if overflow else f"Status.exited {expected}"
    claim = """from Prim.Native.Nat use ◌+◌
use RattleBehavior.Behavior as Status
from RattleWasm.Observation use behavior
""" + claim + f"""
timeline :
    let seen = behavior program launch in
    ((seen 0).status ≡ Status.running)
    × ((seen (duration - 1)).status ≡ Status.running)
    × ((seen duration).status ≡ {status})
    × ((seen (duration + 1)).status ≡ {status})
timeline = (refl, refl, refl, refl)
"""
    if exact is not None:
        claim += f"""
exact : duration ≡ {exact}
exact = refl
"""
        required.add("exact")
    if pinned:
        # Check both observing every instruction and sampling at 0, 0,
        # 2, 4, ... on the computed-address command.
        claim = """from RattleWasm.Observation use every_step
""" + claim + f"""
abbrev tick : ℕ → ℕ
tick n = (n - 1) + (n - 1)

all_steps : Allows (compiler_source entries {next(iter(table))} {stack}) (λ _ _. false)
    (behavior program launch)
all_steps = every_step {{code = program}} {{entry = launch}} sample.0.behavior

sampled : Allows (compiler_source entries {next(iter(table))} {stack}) (λ _ _. false)
    (λ n. behavior program launch (tick n))
sampled = sample.0.behavior _ (record {{
    clock = tick;
    ordered = λ _. omega;
    unbounded = λ n. (n + 1, omega);
    reads = λ _. refl;
}})
"""
        required.update({"all_steps", "sampled"})
        # Keep the independent request lemmas and instruction-level examples
        # on exactly the compiler output used by the end-to-end certificate.
        claim = """from RattleWasm.Checks use dynamic_payload
from RattleWasm.Wide use dynamic_image
""" + claim + f"""
same_projection : entries ≡ [ ({next(iter(table))}, dynamic_payload) ]
same_projection = refl

same_image : program ≡ dynamic_image
same_image = refl
"""
        required.update({"same_projection", "same_image"})
    check_claim(theory, module, stack, claim, {"RattleWasm.Trap"} if overflow else set(), required, source)
    check_modes(module, 134 if overflow else expected, trap=overflow)
    timing = f"in {exact} steps" if exact is not None else f"within {budget} steps"
    status = "stack overflow" if overflow else f"exit {expected}"
    print(f"AnTT replay and WasmEdge agree for {(source or module).stem} {timing}, {status}.")


def reject_replay(theory, claim, change, lemma="checked", *, diagnostic="TypeMismatch"):
    (theory / "Lib.antt").write_text(claim)
    dependents = ("checked", "certificate", "sample") if lemma == "compared" else ("certificate", "sample")
    reference.expect_failure(theory, lemma, *dependents, diagnostic=diagnostic)
    print(f"AnTT rejected {change} at {lemma} despite the matching sample exit.")


def verify_cycle(theory, module, table, stack, prefix, period, *, source=None):
    claim = cycle_claim(module, table, stack, prefix, period)
    check_claim(theory, module, stack, claim, {"RattleWasm.Cycle"}, set(), source)
    check_silence(module, source, prefix, period)


def check_silence(module, source, prefix, period):
    print(f"AnTT proved silent divergence for {(source or module).stem} with prefix {prefix}, period {period}.")
    # Independent engine smoke test. Only the proof above establishes divergence.
    for mode, command in mode_commands(module):
        try:
            result = subprocess.run(command, capture_output=True, timeout=1)
        except subprocess.TimeoutExpired as e:
            if e.stdout or e.stderr:
                raise SystemExit(f"unexpected {mode} output: {e.stdout!r} {e.stderr!r}")
        else:
            raise SystemExit(f"unexpected {mode} termination: {result}")
    print("All three WasmEdge modes remained silent during bounded observation.")


def check_saturating_product(theory):
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_saturating.rt"
        module = Path(work) / "saturating.wasm"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, budget=377, exact=377, source=source)
        # Clear bit 31 of the low word or replace the high word with a >> 32.
        # Both corrupt only the overflowing product and still cause saturation.
        original = module.read_bytes()
        for before, after, word in [
                ("20 0e 42 ff ff ff ff 0f 83", "20 0e 42 ff ff ff ff 07 83", "low"),
                ("20 19 10 06", "20 07 10 06", "high")]:
            if original.count(bytes.fromhex(before)) != 1:
                raise SystemExit(f"missing the {word} half of the widening product")
            module.write_bytes(original.replace(bytes.fromhex(before), bytes.fromhex(after)))
            check_modes(module, 42, trap=False)
            reject_replay(theory, replay_claim(module, table, 512, 42, budget=377),
                          f"a changed {word} word before saturation")


def check_integers(theory):
    check_saturating_product(theory)
    with tempfile.TemporaryDirectory() as work:
        for name, steps in [("bits32", 128), ("bits64", 130), ("zeros", 144),
                            ("rotate", 121), ("casts", 60), ("boundary", 105), ("signed_arg", 51)]:
            source = ROOT / f"tests/wasm/replay_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table = compile_projected(source, module, 512)
            verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            if name != "bits32":
                continue
            # Keep the file and replace the MIR's u32 bitwise OR by AND.
            key = list(table)[1]
            before = bytes.fromhex("02 0b 06 02 00 00 01 06 02 04")
            if table[key].count(before) != 1:
                raise SystemExit("expected x | 4 in projected MIR")
            table[key] = table[key].replace(before, before.replace(b"\x0b", b"\x0a"))
            reject_replay(theory, replay_claim(module, table, 512, 42), "a different MIR bit operation")


def check_bulk(theory):
    cases = [("fill", 158), ("copy", 183), ("move", 195), ("zero", 126),
             ("ptr", 81), ("map", 1361), ("equal", 129)]
    with tempfile.TemporaryDirectory() as work:
        for name, steps in cases:
            source = ROOT / f"tests/wasm/replay_bulk_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 512)
            if name == "map":
                verify_refusals(theory, module, table, 512, 42, [], budget=steps, source=source,
                                growth=65536, growth_budget="wasm", statics=rows)
            elif rows:
                verify_statics(theory, module, table, rows, 512, 42, budget=steps, source=source)
            else:
                verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            if name == "move":
                # Both copies overlap. A nonoverlap precondition faults
                # before the load, even though Wasm accepts both ranges.
                key = list(table)[-1]
                before = bytes.fromhex("03 05 00 04 06 00 00 00 00 01 00 00 00 03")
                if table[key].count(before) != 1:
                    raise SystemExit("expected a packed CopyBytes statement")
                table[key] = table[key].replace(before, before[:2] + bytes([1]) + before[3:])
                reject_replay(theory, static_claim(module, table, rows, 512, 42),
                              "overlap under a nonoverlapping MIR copy")
            if name == "equal":
                # Every byte is 42. A self-copy at either endpoint and
                # a zero-length copy preserve the entire memory image.
                body = module.read_bytes()
                args = bytes.fromhex("20 01 a7 20 00 a7 20 03 a7 fc 0a 00 00")
                if body.count(args) != 1:
                    raise SystemExit("unexpected memory.copy operands")
                for index, value, label in [(1, 0, "destination"), (4, 1, "source")]:
                    changed = bytearray(args)
                    changed[index] = value
                    module.write_bytes(body.replace(args, changed))
                    check_modes(module, 42, trap=False)
                    reject_replay(theory, static_claim(module, table, rows, 512, 42),
                                  f"a different bulk {label}")
                zero = args[:6] + bytes.fromhex("41 00 01") + args[9:]
                module.write_bytes(body.replace(args, zero))
                check_modes(module, 42, trap=False)
                reject_replay(theory, static_claim(module, table, rows, 512, 42),
                              "a different bulk byte count")


def check_widths(theory):
    check_bulk(theory)
    check_integers(theory)
    # Three unary helpers differ only in parameter or result width.
    widths = """fn narrow(x: u32) -> u32 {
    if x == 7 { 42 } else { 1 }
}

fn widen(x: u32) -> u64 {
    if x == 42 { 0x1122334455667788 } else { 1 }
}

fn wide(x: u64) -> u64 {
    if x == 0x1122334455667788 { 42 } else { 2 }
}

fn main() -> u8 {
    if wide(widen(narrow(7))) == 42 { 42 } else { 0 }
}
"""
    # Pass a pointer into the caller's live block and use both halves of a u64.
    word = """fn update(slot: &mut u64, x: u64) -> u64 {
    *slot = x;
    *slot
}

fn main() -> u8 {
    let mut value = 7u64;
    let v = update(&mut value, 0x89abcdef12345678);
    if v == 0x89abcdef12345678 { 42 } else { 0 }
}
"""
    half = """fn swap(slot: &mut u16, x: u16) -> u16 {
    let old = *slot;
    *slot = x;
    old
}

fn main() -> u8 {
    let mut value = 7u16;
    let old = swap(&mut value, 0x89ab);
    if value == 0x89ab { if old == 7 { 42 } else { 1 } } else { 0 }
}
"""
    scaled = Path(__file__).with_name("replay_scaled.rt").read_text()
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        for name, text, count in [("widths", widths, 4), ("word", word, 2), ("half", half, 2),
                                  ("scaled", scaled, 2)]:
            module, table = build(folder, text, 64, name=name, functions=count)
            verify_replay(theory, module, table, 64, 42)

        # Both modules agree on every argument, result and exit byte.
        # Only the parameter or only the result changes its Wasm type.
        small = """fn tag(x: u32) -> u32 {
    if x == 7 { 42 } else { 1 }
}

fn main() -> u8 {
    if tag(7) == 42 { 42 } else { 0 }
}
"""
        module, original = build(folder, small, 64, name="bits", functions=2)
        verify_replay(theory, module, original, 64, 42)
        for label, site in [("parameter", "x: u32"), ("result", "-> u32")]:
            wide = small.replace(site, site.replace("u32", "u64"))
            other, table = build(folder, wide, 64, name="bits", functions=2)
            if list(original) != list(table):
                raise ValueError(f"{label} width change affected function IDs")
            verify_replay(theory, other, table, 64, 42)
            reject_replay(theory, replay_claim(other, original, 64, 42), f"mismatched {label} width")


def check_aggregate_calls(theory):
    cases = [("zero", 47), ("short", 72), ("array", 112), ("words", 107),
             ("borrow", 79), ("three", 102), ("quad", 74)]
    with tempfile.TemporaryDirectory() as work:
        for name, steps in cases:
            source = ROOT / f"tests/wasm/replay_abi_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 512)
            if name == "array":
                verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            else:
                verify_statics(theory, module, table, rows, 512, 42, budget=steps, source=source)
            if name != "quad":
                continue
            # main observes only the first of four words. Independently
            # change a parameter and a result without touching that word.
            body = module.read_bytes()
            for before, after, change in [
                    ("20 03 10 03", "20 02 10 03", "a repeated third argument word"),
                    ("20 07 0f", "20 06 0f", "a repeated third result word")]:
                if body.count(bytes.fromhex(before)) != 1:
                    raise SystemExit(f"unexpected multi-value code for {change}")
                module.write_bytes(body.replace(bytes.fromhex(before), bytes.fromhex(after)))
                check_modes(module, 42, trap=False)
                reject_replay(theory, static_claim(module, table, rows, 512, 42), change)


def check_indirect_calls(theory):
    cases = [("nested", 189), ("multi", 198), ("borrow", 169), ("bulk", 112),
             ("tail", 129), ("unused", 98), ("ignore", 57), ("live", 113)]
    # Each edit leaves the program's exit status unchanged.
    edits = {
        # The callee never reads its second word.
        "ignore": [("42 02 37 03 08", "42 03 37 03 08", "a changed indirect argument")],
        # The caller discards the entire result. Repeat the first 16 bytes.
        "unused": [("20 02 fd 00 03 10", "20 02 fd 00 03 00", "a corrupted indirect return"),
                   ("41 28 6a 20 00 10 03", "41 30 6a 20 00 10 03", "a result above the stack")],
        # The 72nd byte of the copy into a MIR block is already zero.
        "bulk": [("6a 41 c8 00 fc 0a", "6a 41 c7 00 fc 0a", "a short bulk store")],
    }
    with tempfile.TemporaryDirectory() as work:
        for name, steps in cases:
            source = ROOT / f"tests/wasm/replay_large_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 512)
            if rows:
                verify_statics(theory, module, table, rows, 512, 42, budget=steps, source=source)
            else:
                verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            body = module.read_bytes()
            for before, after, change in edits.get(name, []):
                if body.count(bytes.fromhex(before)) != 1:
                    raise SystemExit(f"unexpected indirect code for {change}")
                module.write_bytes(body.replace(bytes.fromhex(before), bytes.fromhex(after)))
                check_modes(module, 42, trap=False)
                reject_replay(theory, replay_claim(module, table, 512, 42), change)
            if name == "unused":
                # 80 caller bytes plus 48 callee bytes. A pending result
                # is abandoned only at the actual failing guard.
                table = compile_projected(source, module, 112)
                verify_replay(theory, module, table, 112, "overflow", source=source)


def check_aggregates(theory):
    check_aggregate_calls(theory)
    check_indirect_calls(theory)
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        # A nonzero copy between live blocks uses 8, 4, 2 and 1 bytes,
        # including a destination whose address is odd.
        copied = Path(__file__).with_name("replay_copy.rt").read_text()
        module, table = build(folder, copied, 64, name="copied", functions=1)
        verify_replay(theory, module, table, 64, 42)

        scaled = Path(__file__).with_name("replay_scaled.rt").read_text()
        text = scaled.replace("[0u32; 2]", "[0u32; 4]").replace("pick(0, 42)", "pick(2, 42)")
        module, table = build(folder, text, 64, name="split", functions=2)
        verify_replay(theory, module, table, 64, 42)
        # The second store writes zeros over zero-initialized memory.
        # All three edits preserve both the exit byte and the memory image.
        original = module.read_bytes()
        second = bytes.fromhex("37 02 08")  # i64.store offset=8 align=4
        if original.count(second) != 1:
            raise ValueError("ambiguous second aggregate store")
        for label, replacement in [("misdirected", "37 02 00"),  # offset=0
                                   ("short", "3e 02 08"),  # i64.store32
                                   ("missing", "1a 1a 01")]:  # drop, drop, nop
            edited = folder / f"{label}.wasm"
            edited.write_bytes(original.replace(second, bytes.fromhex(replacement)))
            check_modes(edited, 42, trap=False)
            reject_replay(theory, replay_claim(edited, table, 64, 42),
                          f"a {label} second aggregate store")


def check_cycles(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        module, table = build(folder, "fn main() -> u8 { loop {} }", 64, name="spin", functions=1)
        verify_cycle(theory, module, table, 64, 2, 2)
        # One turn returns the MIR thread to its starting point. The Wasm
        # branch still has to execute before its state can repeat.
        (theory / "Lib.antt").write_text(cycle_claim(module, table, 64, 2, 1))
        reference.expect_failure(theory, "observed", "certificate", "sample")
        print("AnTT rejected a period that closes only on the MIR side.")

        toggle = """fn main() -> u8 {
    let mut tag = 0u32;
    loop {
        if tag == 0 { tag = 1; } else { tag = 0; }
    }
}
"""
        module, table = build(folder, toggle, 64, name="toggle", functions=1)
        verify_cycle(theory, module, table, 64, 4, 20)

        calls = """fn main() -> u8 {
    let mut value = 0u32;
    loop {
        value = value.wrapping_mul(0);
    }
}
"""
        module, table = build(folder, calls, 64, name="repeat", functions=2)
        verify_cycle(theory, module, table, 64, 30, 12)

        live = Path(__file__).with_name("replay_loop.rt").read_text()
        module, table = build(folder, live, 64, name="live", functions=1)
        verify_cycle(theory, module, table, 64, 26, 2)
        check_extension(theory, module, table, 64, claim=cycle_claim(module, table, 64, 26, 2),
                        outcome="diverges")
        # Keep the exact looping file but supply a terminating MIR branch.
        other, changed = build(folder, live.replace("== 42", "== 7"), 64, name="other", functions=1)
        check_modes(other, 42, trap=False)
        (theory / "Lib.antt").write_text(cycle_claim(module, changed, 64, 26, 2))
        reference.expect_failure(theory, "checked", "certificate", "sample", diagnostic="NoProofFound")
        print("AnTT rejected terminating MIR paired with the looping Wasm file.")
        # A trap is also a fixed point of run. It cannot provide a turn.
        short, table = build(folder, live, 0, name="short", functions=1)
        check_modes(short, 134, trap=True)
        (theory / "Lib.antt").write_text(cycle_claim(short, table, 0, 8, 2))
        reference.expect_failure(theory, "checked", "certificate", "sample", diagnostic="NoProofFound")
        print("AnTT rejected a stationary trap as evidence of divergence.")


def check_overflows(theory):
    # Pin the first trap independently of the inferred guard position.
    text = TREE_SOURCE
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        for stack, exact in [(0, 8), (16, 36), (48, 78)]:
            module, table = build(folder, text, stack, name="overflow", functions=3)
            verify_replay(theory, module, table, stack, "overflow", exact=exact)
            if stack == 0:
                # The bottom and top are equal. Reading the wrong global still
                # triggers unreachable on exactly the same instruction.
                guard = bytes.fromhex("23 00 23 01 6b 41 10 49 04 40 00 0b")
                body = module.read_bytes()
                if guard not in body:
                    raise SystemExit("missing stack guard")
                edited = folder / "wrong-global.wasm"
                edited.write_bytes(body.replace(guard, b"\x23\x01" + guard[2:], 1))
                check_modes(edited, 134, trap=True)
                (theory / "Lib.antt").write_text(overflow_claim(edited, table, stack))
                reference.expect_failure(theory, "checked", "certificate", "sample", diagnostic="NoProofFound")
                print("AnTT rejected a malformed guard with the same trap and step count.")
        check_extension(theory, module, table, 48, claim=overflow_claim(module, table, 48),
                        outcome="stack_overflow")
        # A later trap cannot justify refusing the earlier, successful guard.
        changed = overflow_claim(module, table, 48, guard_at=29)
        (theory / "Lib.antt").write_text(changed)
        reference.expect_failure(theory, "checked", "certificate", "sample", diagnostic="NoProofFound")
        print("AnTT rejected an earlier successful guard despite the eventual stack trap.")


def verify_summaries(theory, module, table, stack, expected, budget, *, source=None, exact=None,
                     statics=None, final_bytes=None):
    claim, helpers = summary_claim(module, table, stack, expected, budget=budget, statics=statics)
    overflow = expected == "overflow"
    modules = SUMMARY_MODULES | ({"RattleWasm.SummaryGuard", "RattleWasm.Trap"} if overflow else set())
    modules.update(store_modules(helpers))
    required = {"summarized"}
    if statics:
        modules.update(STATIC_MODULES)
        required.update(STATIC_CHECKS)
    if exact:
        total, replayed = exact
        claim += f"""
exact : (duration ≡ {total}) × (Summary.replayed plan ≡ {replayed})
exact = (refl, refl)
"""
        required.add("exact")
    if final_bytes is not None:
        address, data = final_bytes
        if not data:
            raise ValueError("expected at least one byte")
        reads = ", ".join(f"st.memory.contents {address + i}" for i in range(len(data)))
        claim = "from RattleWasm.Machine use stopped\n" + claim + f"""
abbrev bytes_at_stop : State → List ℕ
bytes_at_stop (stopped st _) = [ {reads} ]
bytes_at_stop _ = []

retained : bytes_at_stop (run program duration launch) ≡ {reference.literal(data)}
retained = refl
"""
        required.add("retained")
    check_claim(theory, module, stack, claim, modules, required, source)
    check_modes(module, 134 if overflow else expected, trap=overflow)
    status = "stack overflow" if overflow else f"exit {expected}"
    print(f"AnTT and WasmEdge agree for {(source or module).stem} with {len(helpers)} "
          f"recursive helper(s), budget {budget}, {status}.")


def check_summaries(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        # Two caller allocations survive the summarized call, which consumes
        # exactly the remaining stack. The caller reads its tag on return.
        deep = TREE_SOURCE.replace("= 2u32", "= 4096u32").replace("*w == 2", "*w == 4096")
        stack = 16 * (4096 + 2)
        total = 29 * 4096 + 89
        module, table = build(folder, deep, stack, name="deep", functions=3)
        verify_summaries(theory, module, table, stack, 42, total, exact=(total, 63))
        (theory / "Lib.antt").write_text(summary_claim(module, table, stack, 42, budget=total - 1)[0])
        reference.expect_failure(theory, "bounded", "stable", diagnostic="TacticRefused")
        print("AnTT charged the full execution cost of the recursive helper.")

        # With one fewer frame there is no unwinding. The final guard
        # refuses the base case, after exactly 4,096 successful entries.
        module, table = build(folder, deep, stack - 16, name="short", functions=3)
        verify_summaries(theory, module, table, stack - 16, "overflow", 86052, exact=(86052, 28))
        huge = deep.replace("4096", "4294967295")
        module, table = build(folder, huge, 16, name="first", functions=3)
        verify_summaries(theory, module, table, 16, "overflow", 36, exact=(36, 28))

        repeated = """fn descend(n: u32) -> u8 {
    if n == 0 { 14 } else { descend(n - 1) }
}

fn main() -> u8 {
    descend(128) + descend(0) + descend(256)
}
"""
        module, table = build(folder, repeated, 4128, name="repeated", functions=2)
        verify_summaries(theory, module, table, 4128, 42, 12000, exact=(11269, 55))

        # Changing just the second MIR argument changes the depth while
        # preserving the result. The first call has already resumed.
        shifted = repeated.replace("descend(0)", "descend(1)")
        other, changed = build(folder, shifted, 4128, name="shifted", functions=2)
        check_modes(other, 42, trap=False)
        (theory / "Lib.antt").write_text(summary_claim(module, changed, 4128, 42, budget=12000)[0])
        reference.expect_failure(theory, "checked", "certificate", "sample",
                                 branches={"observed": "checked", "stable": "certificate"})
        print("AnTT rejected a disagreement at the second summarized call.")

        # The first two calls return. Only the third runs out of space.
        module, table = build(folder, repeated, 4112, name="later", functions=2)
        verify_summaries(theory, module, table, 4112, "overflow", 9171, exact=(9171, 23))


def recursive_claim(module, table, expected, *, stack=64, kind="single", result=41):
    main, descend, *_ = table
    kind = f"Descend.{kind}"
    return "use RattleWasm.Descend\n" + replay_claim(module, table, stack, expected) + f"""
recursive : Descend.BoundsFor {kind} (compiler_source entries {main} {stack}).program program {descend} 3 {result}
recursive = subst (λ src. Descend.BoundsFor {kind} src.program program {descend} 3 {result})
    (Reference.same_source entries {main} {stack} aligned)
    (Descend.prove_for {kind} [] entries {main} {stack} program {descend} 3 {result} refl refl omega)
"""


def check_branches(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        text = Path(__file__).with_name("replay_branches.rt").read_text()
        module, table = build(folder, text, 80, name="branches", functions=2)
        verify_replay(theory, module, table, 80, 42, budget=464, exact=464)
        verify_summaries(theory, module, table, 80, 42, 464, exact=(464, 39))
        proof = recursive_claim(module, table, 42, stack=80, kind="twice", result=42)
        check_claim(theory, module, 80, proof, {"RattleWasm.Recursion", "RattleWasm.Descend"},
                    {"recursive"}, None)

        # A full binary tree uses one child's space at a time. Both children
        # contribute to the cost, even though the first result is discarded.
        deep = text.replace("visit(3)", "visit(16)")
        module, table = build(folder, deep, 288, name="full", functions=2)
        total = 57 * 2**16 + 8
        verify_summaries(theory, module, table, 288, 42, total, exact=(total, 39))
        (theory / "Lib.antt").write_text(summary_claim(module, table, 288, 42, budget=total - 1)[0])
        reference.expect_failure(theory, "bounded", "stable", diagnostic="TacticRefused")
        module, table = build(folder, deep, 272, name="short", functions=2)
        verify_summaries(theory, module, table, 272, "overflow", 357, exact=(357, 13))

        # The zero argument never reaches either call. The universal bounds
        # must still reject a different argument at the second site.
        inactive = text.replace("visit(3)", "visit(0)")
        module, table = build(folder, inactive, 64, name="base", functions=2)
        other, changed = build(folder, inactive.replace("visit(next)\n", "visit(0)\n"),
                               64, name="changed", functions=2)
        check_modes(other, 42, trap=False)
        for binary, projection in [(module, changed), (other, table)]:
            proof = recursive_claim(binary, projection, 42, kind="twice", result=42)
            (theory / "Lib.antt").write_text(proof)
            reference.expect_failure(theory, "recursive")
        print("AnTT charged both subtrees and rejected an altered, unexecuted second self-call.")


def check_split(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        text = Path(__file__).with_name("replay_split.rt").read_text()
        module, table = build(folder, text, 96, name="split", functions=2)
        verify_replay(theory, module, table, 96, 42, budget=440, exact=440)
        verify_summaries(theory, module, table, 96, 42, 440, exact=(440, 39))

        # The second child has a smaller argument. It reuses the space
        # of the first child, while both contribute to the step count.
        a, b = 26, 63
        depth = 22
        for _ in range(depth):
            a, b = b, 40 + a + b
        total = a + 39
        deep = text.replace("visit(4)", f"visit({depth})")
        stack = 16 * (depth + 2)
        module, table = build(folder, deep, stack, name="nested", functions=2)
        verify_summaries(theory, module, table, stack, 42, total, exact=(total, 39))
        (theory / "Lib.antt").write_text(summary_claim(module, table, stack, 42, budget=total - 1)[0])
        reference.expect_failure(theory, "bounded", "stable", diagnostic="TacticRefused")
        module, table = build(folder, deep, stack - 16, name="short", functions=2)
        refused = 13 + 21 * depth + 8
        verify_summaries(theory, module, table, stack - 16, "overflow", refused, exact=(refused, 13))

        # At one, only the first call runs. Both definitions must still
        # compute the correct second argument for every larger input.
        one = text.replace("visit(4)", "visit(1)")
        module, table = build(folder, one, 64, name="one", functions=2)
        other, changed = build(folder, one.replace("visit(next - 1)", "visit(next - 0)"),
                               64, name="changed", functions=2)
        check_modes(other, 42, trap=False)
        for binary, projection in [(module, changed), (other, table)]:
            proof = recursive_claim(binary, projection, 42, kind="split", result=42)
            (theory / "Lib.antt").write_text(proof)
            reference.expect_failure(theory, "recursive")
        print("AnTT checked unequal child ranks and rejected a different second decrement.")


def check_recursive_store(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        text = Path(__file__).with_name("replay_recursive_store.rt").read_text()
        module, table = build(folder, text, 80, name="write", functions=2)
        verify_replay(theory, module, table, 80, 42, budget=181, exact=181)
        verify_summaries(theory, module, table, 80, 42, 181, exact=(181, 52))
        module, table = build(folder, text, 64, name="denied", functions=2)
        verify_replay(theory, module, table, 64, "overflow", budget=101, exact=101)
        verify_summaries(theory, module, table, 64, "overflow", 101, exact=(101, 18))

        # Carry the changed caller byte through all 2,048 returns.
        deep = text.replace("visit(3,", "visit(2048,")
        stack = 16 * (2048 + 2)
        total = 33 * 2048 + 30 + 52
        module, table = build(folder, deep, stack, name="deep_store", functions=2)
        verify_summaries(theory, module, table, stack, 42, total, exact=(total, 52))

        # Both invocations update the same live block and its access history.
        twice = text.replace("let v = visit(3,", "let _ = visit(2, &mut tag);\n    let v = visit(3,")
        module, table = build(folder, twice, 80, name="repeat_store", functions=2)
        verify_summaries(theory, module, table, 80, 42, 281, exact=(281, 56))

        # A later pure call may return or overflow after the write.
        mixed = folder / "mixed.rt"
        mixed.write_text(text.replace("fn main()", """static DEPTH: u32 = 3;

fn scalar(n: u32) -> u8 {
    if n == 0 { 0 } else { scalar(n - 1) }
}

fn main()""").replace("visit(3,", "visit(DEPTH,").replace("tag + v", "tag + v + scalar(128)"))
        for stack, expected, cost, replayed in [(2080, 42, 3929, 62), (2064, "overflow", 2855, 30)]:
            module = mixed.with_suffix(".wasm")
            table, statics = compile_tables(mixed, module, stack)
            verify_summaries(theory, module, table, stack, expected, cost, statics=statics,
                             exact=(cost, replayed))

        # Both destinations start at zero. A write to the other live
        # byte preserves the sum, but disagrees with the MIR pointer.
        alternate = text[:text.index("fn main()")] + """fn main() -> u8 {
    let mut a = 0u8;
    let mut b = 0u8;
    let x = &mut a;
    let y = &mut b;
    let v = visit(3, x);
    *x + *y + v
}
"""
        module, table = build(folder, alternate, 96, name="left_store", functions=2)
        other, changed = build(folder, alternate.replace("visit(3, x)", "visit(3, y)"),
                               96, name="right_store", functions=2)
        verify_summaries(theory, module, table, 96, 42, 512)
        verify_summaries(theory, other, changed, 96, 42, 512)
        (theory / "Lib.antt").write_text(summary_claim(other, table, 96, 42)[0])
        reference.expect_failure(theory, "checked", "certificate", "sample",
                                 branches={"observed": "checked", "stable": "certificate"})
        print("AnTT rejected a recursive write to a different live byte despite the same exit.")


def check_retained(theory, host, module, table, stack, expected, total, replayed, data):
    # The caller keeps its live slots together in the top 16-byte frame.
    address = 1024 + stack - 16
    verify_summaries(theory, module, table, stack, expected, total, exact=(total, replayed),
                     final_bytes=(address, data))
    if host:
        status = -1 if expected == "overflow" else expected
        subprocess.run([host, module, module.with_suffix(".aot.wasm"), str(status),
                        str(address), *map(str, data)], check=True, timeout=60)


def reject_store_change(theory, folder, module, table, text, stack, total):
    # Both variants return the same byte. Neither cross-pair can justify the call.
    other, changed = build(folder, text, stack, name="edited", functions=2)
    check_modes(other, 42, trap=False)
    for binary, projection in [(module, changed), (other, table)]:
        claim = summary_claim(binary, projection, stack, 42, budget=total)[0]
        (theory / "Lib.antt").write_text(claim.split("abbrev plan :")[0])
        reference.expect_failure(theory, "route")
    print("AnTT rejected a changed recursive write despite the same exit.")


def check_descent_store(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        host = build_host(folder, "retained_host")
        text = Path(__file__).with_name("replay_descent_store.rt").read_text()

        # Inspect the caller's byte in the stopped machine independently
        # of the call proof. A trap cannot execute the refused frame's store.
        for stack, expected, total, replayed, value in [(80, 42, 193, 52, 41), (64, "overflow", 113, 18, 7),
                                                       (16, "overflow", 26, 18, 0)]:
            module, table = build(folder, text, stack, name=f"store_{stack}", functions=2)
            verify_replay(theory, module, table, stack, expected, budget=total, exact=total)
            check_retained(theory, host, module, table, stack, expected, total, replayed, [value])
            if expected == 42:
                # The leaf hides this changed byte in both successful builds.
                edited = text.replace("*target = 7;", "*target = 8;")
                reject_store_change(theory, folder, module, table, edited, stack, total)

        # Only one frame fits. Checking all missing frames would require
        # over four billion writes, including the unreachable leaf store.
        huge = text.replace("visit(3,", "visit(4294967295,")
        module, table = build(folder, huge, 32, name="one_store", functions=2)
        check_retained(theory, host, module, table, 32, "overflow", 55, 18, [7])

        deep = text.replace("visit(3,", "visit(128,")
        total = 37 * 128 + 30 + 52
        module, table = build(folder, deep, 2080, name="many_stores", functions=2)
        verify_summaries(theory, module, table, 2080, 42, total, exact=(total, 52))

        # Revisit the same call site with a different rank each time.
        # The fourth descent overwrites 41 before it can refuse its leaf.
        loop = text[:text.index("fn main()")] + """fn main() -> u8 {
    let mut tag = 0u8;
    let mut n = 0u32;
    while n < 4 {
        let _ = visit(n, &mut tag);
        n += 1;
    }
    tag + 1
}
"""
        for stack, expected, cost, replayed, value in [(80, 42, 468, 126, 41), (64, "overflow", 375, 79, 7)]:
            module, table = build(folder, loop, stack, name="loop_store", functions=2)
            check_retained(theory, host, module, table, stack, expected, cost, replayed, [value])


def check_mixed_stores(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        host = build_host(folder, "retained_host")
        # Borrow the third element of the same block for the second
        # helper. Only that element can change after the first return.
        array = Path(__file__).with_name("replay_indexed_store.rt").read_text().split("fn main()")[0]
        scalar = Path(__file__).with_name("replay_descent_store.rt").read_text().split("fn main()")[0]
        write = scalar[scalar.index("fn visit"):].replace("visit(", "write(")
        write = write.replace("= 41;", "= 1;").replace("= 7;", "= 12;")
        text = array + write + """fn main() -> u8 {
    let mut tag = [0u8; 4];
    let _ = visit(3, &mut tag);
    let _ = write(4, &mut tag[2]);
    tag[0] + tag[2]
}
"""
        for stack, expected, total, replayed, data in [
                (96, 42, 465, 91, [41, 9, 1, 9]),
                (80, "overflow", 365, 45, [41, 9, 12, 9])]:
            module, table = build(folder, text, stack, name=f"mixed_{stack}", functions=3)
            check_retained(theory, host, module, table, stack, expected, total, replayed, data)


def check_indexed_store(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        host = build_host(folder, "retained_host")
        text = Path(__file__).with_name("replay_indexed_store.rt").read_text()
        # The refused frame and pending returns must leave every slot alone.
        for stack, expected, total, replayed, data in [
                (80, 42, 266, 70, [41, 9, 9, 9]),
                (64, "overflow", 149, 36, [0, 7, 7, 7]),
                (48, "overflow", 114, 36, [0, 0, 7, 7]),
                (16, "overflow", 44, 36, [0, 0, 0, 0])]:
            module, table = build(folder, text, stack, name=f"array_{stack}", functions=2)
            verify_replay(theory, module, table, stack, expected, budget=total, exact=total)
            check_retained(theory, host, module, table, stack, expected, total, replayed, data)
            if expected == 42:
                edited = text.replace("target[n as usize] = 9;", "target[n as usize] = 8;")
                reject_store_change(theory, folder, module, table, edited, stack, total)

        # Read all five indices after returning, including all the non-leaf writes.
        larger = text.replace("; 4]", "; 5]").replace("visit(3,", "visit(4,").replace(" = 41;", " = 5;")
        larger = larger.replace("tag[0] + v", "tag[0] + tag[1] + tag[2] + tag[3] + tag[4] + v")
        module, table = build(folder, larger, 96, name="all_slots", functions=2)
        check_retained(theory, host, module, table, 96, 42, 390, 139, [5, 9, 9, 9, 9])

        # An index equal to the MIR length is invalid even with linear memory left.
        # With no room for the first frame the same index is never evaluated.
        invalid = text.replace("visit(3,", "visit(4,")
        module, table = build(folder, invalid, 96, name="past_end", functions=2)
        (theory / "Lib.antt").write_text(summary_claim(module, table, 96, 42)[0])
        reference.expect_failure(theory, "checked", "certificate", "sample",
                                 branches={"observed": "checked", "stable": "certificate"})
        module, table = build(folder, invalid, 16, name="before_index", functions=2)
        check_retained(theory, host, module, table, 16, "overflow", 44, 36, [0, 0, 0, 0])


def check_paired_store(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        host = build_host(folder, "retained_host")
        text = Path(__file__).with_name("replay_paired_store.rt").read_text()
        # Descent writes only to the first allocation. The second allocation
        # must retain its initial bytes if any recursive frame is refused.
        for stack, expected, total, replayed, data in [
                (80, 42, 300, 95, [41, 7, 7, 7, 0, 9, 9, 9]),
                (64, "overflow", 183, 61, [0, 7, 7, 7, 0, 0, 0, 0]),
                (48, "overflow", 145, 61, [0, 0, 7, 7, 0, 0, 0, 0]),
                (16, "overflow", 69, 61, [0] * 8)]:
            module, table = build(folder, text, stack, name=f"paired_{stack}", functions=2)
            verify_replay(theory, module, table, stack, expected, budget=total, exact=total)
            check_retained(theory, host, module, table, stack, expected, total, replayed, data)
            if expected == 42:
                edited = text.replace("right[n as usize] = 9;", "left[n as usize] = 9;")
                reject_store_change(theory, folder, module, table, edited, stack, total)

        # The same helper and both arrays remain live. Even reading both
        # destinations after return cannot distinguish this argument swap by exit.
        read = text.replace("= 41;", "= 25;").replace("x[0] + v", "x[0] + y[0] + x[3] + y[3] + v")
        swapped = read.replace("&mut x, &mut y", "&mut y, &mut x")
        module, table = build(folder, read, 80, name="forward", functions=2)
        other, changed = build(folder, swapped, 80, name="reverse", functions=2)
        for binary, projection in [(module, table), (other, changed)]:
            verify_summaries(theory, binary, projection, 80, 42, 512)
        for binary, projection in [(module, changed), (other, table)]:
            (theory / "Lib.antt").write_text(summary_claim(binary, projection, 80, 42)[0])
            reference.expect_failure(theory, "checked", "certificate", "sample",
                                     branches={"observed": "checked", "stable": "certificate"})
        print("AnTT rejected swapped borrow arguments despite identical exit status.")


def check_recursion(theory):
    check_paired_store(theory)
    check_mixed_stores(theory)
    check_indexed_store(theory)
    check_descent_store(theory)
    check_recursive_store(theory)
    check_split(theory)
    check_branches(theory)
    check_summaries(theory)
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        module, table = build(folder, TREE_SOURCE, 64, name="recursive", functions=3)
        check_claim(theory, module, 64, recursive_claim(module, table, 42),
                    {"RattleWasm.Recursion", "RattleWasm.Descend"}, {"recursive"}, None)
        print("AnTT proved return and overflow bounds for every u32 argument of the compiled self-call.")

        # The command calls other(), so both modified helpers are unreachable.
        inactive = TREE_SOURCE.replace("= 2u32", "= 3u32")
        module, table = build(folder, inactive, 64, name="inactive", functions=3)
        other, changed = build(folder, inactive.replace("n - 1", "n - 2"), 64,
                               name="skip", functions=3)
        check_modes(other, 38, trap=False)
        for binary, projection in [(module, changed), (other, table)]:
            (theory / "Lib.antt").write_text(recursive_claim(binary, projection, 38))
            reference.expect_failure(theory, "recursive")
        print("AnTT rejected a changed MIR or Wasm decrement even on the inactive branch.")


def check_thread_locals(theory):
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "tls.wasm"
        source = ROOT / "tests/wasm/replay_tls.rt"
        table, rows = compile_tables(source, module, 512)
        if [data[4] for data in rows.values()] != [2]:
            raise SystemExit("expected only a thread-local declaration")
        verify_statics(theory, module, table, rows, 512, 42, budget=30, source=source)
        reject_replay(theory, static_claim(module, table, dict(rows), 512, 42),
                      "a missing thread-local placement")

        source = ROOT / "tests/wasm/replay_tls_pair.rt"
        table, rows = compile_tables(source, module, 512)
        verify_statics(theory, module, table, rows, 512, 42, budget=72, source=source)
        first, second = [key for key, data in rows.items() if data[4] == 2]
        delta, = [key for key, data in rows.items() if data[4] == 3]
        original = rows.locations[second]
        for base, change in [(rows.locations[first], "overlapping thread-local copies"),
                             (rows.locations[delta], "a thread local overlapping a static"),
                             (1535, "a thread local below the initial stack top")]:
            rows.locations[second] = base
            reject_replay(theory, static_claim(module, table, rows, 512, 42), change)
        rows.locations[second] = original

        # Moving the zero store one byte past SECOND changes neither the
        # final memory contents nor the result of reading FIRST.
        body = module.read_bytes()
        before = bytes.fromhex("42 f9 0d 22 04")
        if original != 1785 or body.count(before) != 1:
            raise SystemExit("expected the address of SECOND at local.tee 4")
        module.write_bytes(body.replace(before, bytes.fromhex("42 fa 0d 22 04")))
        check_modes(module, 42, trap=False)
        reject_replay(theory, static_claim(module, table, rows, 512, 42),
                      "a shifted zero store to a thread local")


def check_static_updates(theory):
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_tls_array.rt"
        module = Path(work) / "array.wasm"
        table, rows = compile_tables(source, module, 512)
        verify_statics(theory, module, table, rows, 512, 42, budget=83, source=source)
        # Keep the pointer, call, access width and address intact. Neither
        # branch of the atomic helper should store 43. The program only
        # reads CACHE again, leaving the wrong VALUE unobserved by the exit.
        body = module.read_bytes()
        before = bytes.fromhex("22 05 20 01 3a 00 00")
        if body.count(before) != 2:
            raise SystemExit("expected the two store arms in the atomic helper")
        module.write_bytes(body.replace(before, bytes.fromhex("22 05 41 2b 3a 00 00")))
        check_modes(module, 42, trap=False)
        claim = static_claim(module, table, rows, 512, 42, budget=83)
        (theory / "Lib.antt").write_text(claim.split("checked : replay_with")[0])
        reference.expect_failure(theory, "reused")
        print("AnTT rejected the changed unread static outside the protected array.")


def check_heap(theory):
    for name, steps in [("box", 22200), ("vec", 23939)]:
        source = ROOT / f"tests/wasm/replay_{name}.rt"
        with tempfile.TemporaryDirectory() as work:
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 8192)
            claim = static_claim(module, table, rows, 8192, 42, budget=steps)
            claim += f"""
exact : duration ≡ {steps}
exact = refl
"""
            check_claim(theory, module, 8192, claim, STATIC_MODULES,
                        STATIC_CHECKS | {"effects", "compared", "before_exit", "exact"}, source)
            check_modes(module, 42, trap=False)
            print(f"AnTT and WasmEdge agree for {source.stem} in {steps} steps, exit 42.")


def check_empty_vec(theory):
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_empty_vec.rt"
        module = Path(work) / "vec.wasm"
        table, rows = compile_tables(source, module, 512)
        sizes = [rows.sizes[key] for key, data in rows.items() if data[4] == 3]
        if len(table) != 145 or len(sizes) != 11 or max(sizes) != 82432:
            raise SystemExit("expected the Vec drop path and the allocator statics")
        verify_statics(theory, module, table, rows, 512, 42, budget=237, source=source)

        # The zero-sized allocator still has an address. The empty Vec
        # bypasses deallocation, so changing only that argument is invisible
        # to WasmEdge. Replay compares the call to the original MIR pointer.
        body = module.read_bytes()
        before = bytes.fromhex("42 01 20 08 20 09 10 07")
        if body.count(before) != 1:
            raise SystemExit("expected the zero-sized allocator argument at call 7")
        module.write_bytes(body.replace(before, bytes.fromhex("42 02") + before[2:]))
        check_modes(module, 42, trap=False)
        claim = static_claim(module, table, rows, 512, 42, budget=237)
        (theory / "Lib.antt").write_text(claim.split("checked : replay_with")[0])
        reference.expect_failure(theory, "reused")
        print("AnTT rejected a changed allocator address despite the same empty Vec result.")


def check_repeated_static(theory):
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_repeated.rt"
        module = Path(work) / "array.wasm"
        table, rows = compile_tables(source, module, 512)
        if list(rows.sizes.values()) != [82432, 1]:
            raise SystemExit("expected 20608 four-byte slots followed by a byte")
        verify_statics(theory, module, table, rows, 512, 42, budget=34, source=source)

        # A repeat of length zero cannot initialize a nonempty array.
        key = next(iter(rows.sizes))
        original = rows[key]
        count = bytes.fromhex("05 09 02 80 50 00 00 00 00 00 00")
        if original.count(count) != 1:
            raise ValueError("expected one repeated slot initializer")
        rows[key] = original.replace(count, count[:3] + bytes(8))
        claim = static_claim(module, table, rows, 512, 42, budget=34)
        (theory / "Lib.antt").write_text(claim.split("apart : Data.separate")[0])
        reference.expect_failure(theory, "initialized")
        rows[key] = original

        # Both slots contain zero. Shifting the last load back one slot
        # must preserve the initial image and still fail the access check.
        body = module.read_bytes()
        load = bytes.fromhex("28 02 fc 8f 05")
        if body.count(load) != 1:
            raise SystemExit("expected a load from the last slot at 83964")
        module.write_bytes(body.replace(load, bytes.fromhex("28 02 f8 8f 05")))
        check_modes(module, 42, trap=False)
        claim = static_claim(module, table, rows, 512, 42, budget=34)
        (theory / "Lib.antt").write_text(claim.split("checked : replay_with")[0])
        reference.expect_failure(theory, "reused")
        print("AnTT rejected an incorrect repeat count and a load from the adjacent equal slot.")


def check_static_stack(theory):
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_static_stack.rt"
        module = Path(work) / "stack.wasm"
        table, rows = compile_tables(source, module, 512)
        verify_statics(theory, module, table, rows, 512, 42, budget=167, source=source)

        # A proposed larger header must disagree with the actual MIR
        # allocation before the saved image can justify any replay move.
        first = next(iter(rows.sizes))
        rows.sizes[first] += 1
        claim = static_claim(module, table, rows, 512, 42, budget=167)
        (theory / "Lib.antt").write_text(claim.split("protected : Protected.Checked")[0])
        reference.expect_failure(theory, "saved")
        rows.sizes[first] -= 1

        # The array initializer is overwritten by fill and copy. Redirect
        # its eight-byte store from the stack to the first static. The exit
        # stays the same, but the memory after this instruction has changed.
        body = module.read_bytes()
        store = bytes.fromhex("37 00 00")
        if body.count(store) != 1 or rows.locations[first] != 1536:
            raise SystemExit("expected an unaligned stack store 16 bytes below DATA")
        module.write_bytes(body.replace(store, bytes.fromhex("37 00 10")))
        check_modes(module, 42, trap=False)
        claim = static_claim(module, table, rows, 512, 42, budget=167)
        (theory / "Lib.antt").write_text(claim.split("reused : replay_with")[0])
        reference.expect_failure(theory, "protected")
        print("AnTT rejected a false block size and a stack store redirected into a static.")


def check_static_buffer(theory):
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_static_buffer.rt"
        module = Path(work) / "buffer.wasm"
        table, rows = compile_tables(source, module, 512)
        if list(rows.sizes.values()) != [16386, 1]:
            raise SystemExit("expected a large buffer and a separate byte")
        verify_statics(theory, module, table, rows, 512, 42, budget=34, source=source)

        # The changed byte is the last byte of the first static. The guest
        # reads its two neighbors and gives the same answer either way.
        other = Path(work) / source.name
        other.write_text(source.read_text().replace("tail: 0", "tail: 9"))
        changed = other.with_suffix(".wasm")
        same, different = compile_tables(other, changed, 512)
        if same != table or different == rows or different.locations != rows.locations:
            raise ValueError("expected only the packet initializer to change")
        check_modes(changed, 42, trap=False)

        # Understate the extent by one. The final image lemma still checks
        # the entire suffix of the MIR block, including the missing byte.
        rows.sizes[next(iter(rows.sizes))] -= 1
        claim = static_claim(changed, table, rows, 512, 42, budget=34)
        (theory / "Lib.antt").write_text(claim.split("abbrev launch : State")[0])
        reference.expect_failure(theory, "image_4", "agrees")

        # Substitute the second memory only at launch, after establishing
        # the original initial image. The saved proof cannot cover it.
        original = static_claim(module, table, rows, 512, 42, budget=34)
        segments = claim.split("segments = ", 1)[1].splitlines()[0]
        header, launch = original.split("launch = ", 1)
        changed_start = header + "launch = " + launch.replace(" segments", " " + segments, 1)
        (theory / "Lib.antt").write_text(changed_start.split("checked : replay_with")[0])
        reference.expect_failure(theory, "reused")
        print("AnTT rejected a changed final byte and reuse of the old image after a memory change.")


def check_static_addresses(theory):
    # main discovers left before right, but the backend processes its
    # pending functions in reverse. The u8 precedes the aligned u32.
    with tempfile.TemporaryDirectory() as work:
        source = ROOT / "tests/wasm/replay_static_calls.rt"
        module = Path(work) / "calls.wasm"
        table, rows = compile_tables(source, module, 512)
        if list(rows.locations.values()) != [1540, 1536]:
            raise SystemExit("expected reverse static discovery order")
        verify_statics(theory, module, table, rows, 512, 42, budget=58, source=source)

        # The legacy format carries no placement hints. The inferred
        # declaration order must fail the initial image comparison here.
        claim = static_claim(module, table, dict(rows), 512, 42)
        (theory / "Lib.antt").write_text(claim.split("abbrev launch : State")[0])
        reference.expect_failure(theory, "agrees")

        first = next(iter(rows.locations))
        main = json.dumps([1, [0] * 4]) + "\n"
        placed = ["static", first, list(rows[first]), 1540]
        _, legacy = projected_tables(main + json.dumps(placed))
        if legacy.locations != {first: 1540} or legacy.sizes:
            raise ValueError("expected an address without a size")
        for size in [True, -1, 2**32, None, "4"]:
            try:
                projected_tables(main + json.dumps([*placed, size]))
            except ValueError as error:
                if "invalid static size" not in str(error):
                    raise
            else:
                raise SystemExit("invalid static size accepted")
        for base in [1536, 1538, 1024]:
            rows.locations[first] = base
            claim = static_claim(module, table, rows, 512, 42)
            (theory / "Lib.antt").write_text(claim.split("apart : Data.separate")[0])
            reference.expect_failure(theory, "initialized")
        print("AnTT refused overlapping, misaligned and below-stack-top static placements.")

        for base in [True, -1, 2**32, None, "1540"]:
            try:
                projected_tables(json.dumps([1, [0] * 4]) + "\n" +
                                 json.dumps(["static", first, list(rows[first]), base]))
            except ValueError as error:
                if "invalid static address" not in str(error):
                    raise
            else:
                raise SystemExit("invalid static address accepted")


def check_initializers(theory):
    check_heap(theory)
    check_empty_vec(theory)
    check_repeated_static(theory)
    check_static_stack(theory)
    check_static_updates(theory)
    check_static_buffer(theory)
    check_static_addresses(theory)
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "loaded.wasm"
        for name, ticks, count in [
                ("static_nested", 47, 1), ("static_uninit", 25, 1), ("static_multi", 40, 4),
                ("static_back", 28, 1), ("static_slice", 42, 2), ("static_chain", 31, 3),
                ("cold_abort", 47, 1)]:
            source = ROOT / f"tests/wasm/replay_{name}.rt"
            table, rows = compile_tables(source, module, 512)
            ids = [key for key, data in rows.items() if data[4] == 3]
            if len(ids) != count:
                raise ValueError(f"{name} should reach {count} distinct statics")
            verify_statics(theory, module, table, rows, 512, 42, budget=ticks, source=source)

            if name == "static_chain":
                # The last block is only reached via a pointer in a repeated initializer.
                missing = rows.copy()
                del missing[ids[-1]]
                claim = static_claim(module, table, missing, 512, 42)
                (theory / "Lib.antt").write_text(claim.split("apart : Data.separate")[0])
                reference.expect_failure(theory, "initialized")

                # Redirect the middle pointer to a different byte that also holds 42.
                key = ids[1]
                target = ids[2].to_bytes(8, "little")
                before = b"\x04" + target + (1).to_bytes(8, "little")
                after = b"\x04" + target + (2).to_bytes(8, "little")
            elif name == "static_slice":
                # One raw byte changes after the element that main reads.
                key = ids[1]
                before, after = b"\x00*\x03\x12\xffA", b"\x00*\x03\x12\xfeA"
            else:
                continue
            if rows[key].count(before) != 1:
                raise ValueError(f"expected a unique initializer in {name}")
            changed = {**rows, key: rows[key].replace(before, after)}
            claim = static_claim(module, table, changed, 512, 42)
            (theory / "Lib.antt").write_text(claim.split("abbrev launch : State")[0])
            reference.expect_failure(theory, "agrees")
            print(f"AnTT rejected the changed {name} initializer before the first instruction.")


def check_statics(theory):
    check_initializers(theory)
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        source = ROOT / "tests/wasm/replay_static_tree.rt"
        tree = folder / "tree.wasm"
        for stack, expected in [(64, 42), (32, "overflow")]:
            table, statics = compile_tables(source, tree, stack)
            verify_statics(theory, tree, table, statics, stack, expected, source=source)
        claim = static_claim(tree, table, statics, 32, "overflow")
        (theory / "Lib.antt").write_text(claim.replace("ticks = duration - 7", "ticks = 1"))
        reference.expect_failure(theory, "checked", "certificate", "sample", diagnostic="NoProofFound")
        print("AnTT rejected a successful guard before a later refusal with statics.")

        # A static load supplies the actual depth at the summarized call.
        deep = folder / "loaded.rt"
        deep.write_text(source.read_text().replace("DEPTH: u32 = 2", "DEPTH: u32 = 4096"))
        for stack, expected, cost, replayed in [(65568, 42, 118851, 41), (65552, "overflow", 86039, 15)]:
            table, statics = compile_tables(deep, tree, stack)
            verify_summaries(theory, tree, table, stack, expected, cost, statics=statics,
                             source=deep, exact=(cost, replayed))

        source = ROOT / "tests/wasm/replay_static_loop.rt"
        loop = folder / "loop.wasm"
        table, statics = compile_tables(source, loop, 32)
        verify_statics(theory, loop, table, statics, 32, None, cycle=(9, 2), source=source)
        (theory / "Lib.antt").write_text(static_claim(loop, table, statics, 32, None, cycle=(9, 1)))
        reference.expect_failure(theory, "observed", "certificate", "sample")
        print("AnTT rejected a one-step period for the loop with repeated static lookups.")

        source = folder / "replay_static.rt"
        source.write_text((ROOT / "tests/wasm/replay_static.rt").read_text())
        module = folder / "mixed.wasm"
        for stack in (64512, 64):
            table, statics = compile_tables(source, module, stack)
            if len(statics) != 3:
                raise ValueError("the two reads of BYTES should share a declaration")
            verify_statics(theory, module, table, statics, stack, 42, source=source)
        check_extension(theory, module, table, 64, statics)

        # A wrong outer ID changes neither the packed initializer nor the run.
        bad = {key + 1: data for key, data in statics.items()}
        (theory / "Lib.antt").write_text(static_claim(module, table, bad, 64, 42))
        reference.expect_failure(theory, "declared", "sample")

        # Change only a byte that the guest never reads. Isolate the initial
        # memory check before replay can independently reject the same bytes.
        other = folder / "unused.wasm"
        source.write_text(source.read_text().replace("[1, 2,", "[9, 2,"))
        same, changed = compile_tables(source, other, 64)
        if same != table or changed == statics:
            raise ValueError("expected only the static initializer to change")
        verify_statics(theory, other, table, changed, 64, 42, source=source)
        for binary, rows in [(module, changed), (other, statics)]:
            claim = static_claim(binary, table, rows, 64, 42)
            (theory / "Lib.antt").write_text(claim.split("abbrev launch : State")[0])
            reference.expect_failure(theory, "agrees")
        print("AnTT rejected wrong declaration IDs and changed unread initializer bytes.")

        # Zero-filled memory, padding between objects and a lookup in a callee.
        for text, expected in [
                ("static ZERO: u8 = 0; fn main() -> u8 { ZERO }", 0),
                ("""static LOW: u8 = 1;
static HIGH: u64 = 0x0102030405060708;
fn fetch() -> u8 { if HIGH == 0x0102030405060708 { 40 + LOW } else { 6 } }
fn main() -> u8 { LOW + fetch() }
""", 42)]:
            source.write_text(text)
            table, statics = compile_tables(source, module, 64)
            verify_statics(theory, module, table, statics, 64, expected, source=source)

        # An equal value at another address must still fail the load event.
        for index, binary in [(3, module), (2, other)]:
            source.write_text(f"static ROW: [u8; 5] = [42; 5]; fn main() -> u8 {{ ROW[{index}] }}")
            table, statics = compile_tables(source, binary, 64)
            verify_statics(theory, binary, table, statics, 64, 42, source=source)
        reject_replay(theory, static_claim(module, table, statics, 64, 42), "a shifted static load")


def check_mappings(theory):
    check_sparse_mapping(theory)
    source = ROOT / "tests/wasm/replay_pages.rt"
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        module = folder / "pages.wasm"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, budget=1024, exact=964, source=source)
        # Both requested sizes fit the same host page and produce the same exit.
        # The runtime argument must agree with the MIR request before rounding.
        small, other = build(folder, source.read_text().replace("4096", "8"), 512,
                             name="pages_small", functions=1)
        check_modes(small, 42, trap=False)
        reject_replay(theory, replay_claim(module, other, 512, 42, budget=1024),
                      "a different map_pages request")
        reject_replay(theory, replay_claim(module, table, 512, 42, budget=1024, override=[69632]),
                      "an aligned address different from the allocator result")
        # The delay for the runtime must still spend all its instructions.
        (theory / "Lib.antt").write_text(replay_claim(module, table, 512, 42, budget=963))
        reference.expect_failure(theory, "observed", "certificate", "sample")
        print("AnTT charged the allocator's instructions to the replay budget.")

    source = ROOT / "tests/wasm/replay_reuse.rt"
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "reuse.wasm"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, budget=2048, exact=1778, source=source)
        # Pin both allocator results. A different address could also yield zero.
        same = replay_claim(module, table, 512, 42, budget=2048, override=[65536, 65536])
        validate_claim(theory, module, same, set(), {"before_exit"})
        # Use the old pointer in MIR's second array cast. Only its provenance
        # differs. The address, bytes and complete Wasm execution stay the same.
        [(main, payload)] = table.items()
        cast = bytes([0, 6, 0, 0, 2, 0, 7])
        if payload.count(cast) != 1:
            raise SystemExit("missing second array cast in the page reuse fixture")
        stale = {main: payload.replace(cast, bytes([0, 6, 0, 0, 1, 0, 7]))}
        reject_replay(theory, replay_claim(module, stale, 512, 42, budget=2048),
                      "the stale pointer at a reused address")
        # Rounding to 4096 hides the wrong unmap size from WasmEdge.
        original = module.read_bytes()
        release = bytes.fromhex("20 00 42 20 10 04")
        if original.count(release) != 1:
            raise SystemExit("missing unmap call in the page reuse fixture")
        other = module.with_name("short-unmap.wasm")
        other.write_bytes(original.replace(release, bytes.fromhex("20 00 42 1f 10 04")))
        check_modes(other, 42, trap=False)
        reject_replay(theory, replay_claim(other, table, 512, 42, budget=2048),
                      "a one-byte-short release")


def check_partial_release(theory):
    source = ROOT / "tests/wasm/replay_partial.rt"
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "partial.wasm"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, budget=1641, exact=1641, source=source)
        same = replay_claim(module, table, 512, 42, budget=1641, override=[65536, 65536])
        validate_claim(theory, module, same, set(), {"before_exit"})
        # A load through the original mapping can still reach its final byte.
        # It cannot reach the first byte even after a new mapping reuses it.
        [(main, payload)] = table.items()
        load = bytes([13, 0, 4, 6, 0, 0])
        if payload.count(load) != 1:
            raise SystemExit("missing load through the new owner of the released page")
        stale = {main: payload.replace(load, bytes([13, 0, 1, 6, 0, 0]))}
        reject_replay(theory, replay_claim(module, stale, 512, 42, budget=1641),
                      "access to a reused page through a hole in a live block")

        # Scale the same access pattern to fifteen Wasm pages. The original
        # owner keeps the tail while another block reuses its first page.
        large = module.with_suffix(".rt")
        large.write_text(source.read_text().replace("4097", "983040").replace("[4096]", "[983039]")
                         .replace("short final page", "final page"))
        table = compile_projected(large, module, 512)
        verify_replay(theory, module, table, 512, 42, budget=1589, exact=1589, source=large)
        # Make the allocator fill the reused range with ones. The program
        # writes 5 before reading the first byte and never reads the others.
        original = module.read_bytes()
        clear = bytes.fromhex("22 02 41 00 20 01 10 12")
        if original.count(clear) != 1:
            raise SystemExit("missing the fill argument in wasi::pages::clear")
        module.write_bytes(original.replace(clear, bytes.fromhex("22 02 41 01 20 01 10 12")))
        check_modes(module, 42, trap=False)
        reject_replay(theory, replay_claim(module, table, 512, 42, budget=1589),
                      "nonzero bytes handed to the new owner of a released page", "compared")


def verify_refusals(theory, module, table, stack, expected, sizes, *, budget, source, statics=None,
                    growth=0, growth_budget="mir", timeline=""):
    claim = refusal_claim(module, table, stack, expected, sizes, growth=growth, growth_budget=growth_budget,
                          budget=budget, statics=statics)
    required = STATIC_CHECKS | {"before_exit", "measured", "audited"}
    if timeline:
        required.add("timeline")
        claim = ("from native.Bool use eqb\nfrom RattleBehavior.Budget use mapped_bytes, unmappings\n"
                 + claim + timeline)
    modules = STATIC_MODULES | {"RattleWasm.Refusal", "RattleWasm.Timeline", "RattleWasm.ReplayRange",
                                "RattleWasm.PageBudget"}
    check_claim(theory, module, stack, claim, modules, required, source)
    check_modes(module, expected, trap=False)
    print(f"AnTT and WasmEdge agree for {source.stem}, exit {expected}. "
          f"Checked map refusals {sizes} and {growth} growth bytes ({growth_budget} budget).")
    return claim


def check_refusals(theory):
    source = ROOT / "tests/wasm/replay_capacity.rt"
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "capacity.wasm"
        table = compile_projected(source, module, 512)
        sizes = [4294901761, 4294967296]
        # Refusals count at the matching return, in units of 4 KiB.
        timeline = """
timeline :
    let seen = Refusal.behavior program page_mapper launch in
    (duration ≡ 116)
    × ((seen 36).ledger.refused_maps (λ _. true) ≡ 0)
    × ((seen 37).ledger.refused_maps (λ _. true) ≡ 1)
    × ((seen 73).ledger.refused_maps (λ _. true) ≡ 1)
    × ((seen 74).ledger.refused_maps (λ _. true) ≡ 2)
    × ((seen 116).ledger.refused_maps (λ n. eqb n 4294905856) ≡ 1)
    × ((seen 117).ledger.refused_maps (λ n. eqb n 4294967296) ≡ 1)
timeline = (refl, refl, refl, refl, refl, refl, refl)
"""
        claim = verify_refusals(theory, module, table, 512, 42, sizes, budget=116,
                                source=source, timeline=timeline)
        reject_replay(theory, replay_claim(module, table, 512, 42),
                      "a silent execution that omits both map refusals")
        # Mutate each side independently. An incorrect raw size can round to
        # exactly the same ledger entry and leave the exit status unchanged.
        wrong = reference.literal([sizes[0] + 1, sizes[1]])
        reject_replay(theory, claim.replace("Refusal.last 42 sizes", f"Refusal.last 42 {wrong}", 1),
                      "a different unrounded refusal size in MIR", diagnostic="NoProofFound")
        reversed_sizes = reference.literal(sizes[::-1])
        (theory / "Lib.antt").write_text(
            claim.replace("≡ Refusal.complete sizes", f"≡ Refusal.complete {reversed_sizes}"))
        reference.expect_failure(theory, "measured", "certificate", "sample")
        print("AnTT rejected a reordering of the two runtime refusals.")
        # A request read from the data segment uses the same accounting rule.
        loaded = Path(work) / "loaded.rt"
        loaded.write_text(source.read_text().replace("fn main()", "static SIZE: usize = 4294901761;\n\nfn main()")
                          .replace("map_pages(4294901761)", "map_pages(SIZE)"))
        table, statics = compile_tables(loaded, module, 512)
        if len(statics) != 1:
            raise SystemExit("missing static request size")
        verify_refusals(theory, module, table, 512, 42, sizes, budget=118, source=loaded, statics=statics)

        # Refuse, grow, release, refuse. The host retains its page after the
        # guest releases it. Count the growth at the instruction, not on return.
        source = ROOT / "tests/wasm/replay_growth.rt"
        table = compile_projected(source, module, 512)
        timeline = """
timeline :
    let seen = Refusal.behavior program page_mapper launch in
    (duration ≡ 1215)
    × ((seen 381).ledger.asked mapped_bytes ≡ 0)
    × ((seen 382).ledger.asked mapped_bytes ≡ 65536)
    × ((seen 382).ledger.refused_maps (λ _. true) ≡ 1)
    × ((seen 1172).ledger.refused_maps (λ _. true) ≡ 1)
    × ((seen 1173).ledger.refused_maps (λ _. true) ≡ 2)
    × ((seen 1216).ledger.asked mapped_bytes ≡ 65536)
    × ((seen 1216).ledger.asked unmappings ≡ 0)
timeline = (refl, refl, refl, refl, refl, refl, refl, refl)
"""
        verify_refusals(theory, module, table, 512, 42, sizes, growth=65536, budget=1215,
                        source=source, timeline=timeline)
        # MIR budgets 4 KiB, but the same runtime asks for one whole 64 KiB
        # host page. The unmetered execution check alone accepts this program.
        source = ROOT / "tests/wasm/replay_pages.rt"
        table = compile_projected(source, module, 512)
        claim = refusal_claim(module, table, 512, 42, [], growth=65536, budget=964)
        reject_replay(theory, claim, "growth beyond the current MIR allowance", "audited", diagnostic="NoProofFound")
        claim = verify_refusals(theory, module, table, 512, 42, [], growth=65536, growth_budget="wasm",
                                budget=964, source=source)
        check_extension(theory, module, table, 512, claim=claim, growth_budget="wasm")
        # Dividing the request by 32 KiB instead of 64 KiB asks the host
        # for two pages. Only the first is used, so the exit still matches.
        original = module.read_bytes()
        before = bytes.fromhex("42 80 80 04 80")
        if original.count(before) != 1:
            raise SystemExit("missing host page conversion")
        module.write_bytes(original.replace(before, bytes.fromhex("42 80 80 02 80")))
        check_modes(module, 42, trap=False)
        excessive = refusal_claim(module, table, 512, 42, [], growth=131072, growth_budget="wasm", budget=964)
        reject_replay(theory, excessive, "a second page beyond the rounded budget", "audited", diagnostic="NoProofFound")


def check_sparse_mapping(theory):
    source = ROOT / "tests/wasm/replay_sparse.rt"
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "sparse.wasm"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, budget=922, exact=922, source=source)
        original = module.read_bytes()
        before = bytes.fromhex("41 29 3a 00 00")
        if original.count(before) != 1:
            raise SystemExit("missing intermediate store at the end of the mapping")
        module.write_bytes(original.replace(before, bytes.fromhex("41 28 3a 00 00")))
        check_modes(module, 42, trap=False)
        reject_replay(theory, replay_claim(module, table, 512, 42, budget=922),
                      "an overwritten byte at offset 2097151", "compared")


def check_full_page(theory):
    source = ROOT / "tests/wasm/replay_fullpage.rt"
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "fullpage.wasm"
        table = compile_projected(source, module, 512)
        verify_refusals(theory, module, table, 512, 42, [], growth=65536, budget=932, source=source)
        # Only the last slice sees this byte. The main result, the addresses,
        # the lengths and the growth ledger are unchanged.
        original = module.read_bytes()
        before = bytes.fromhex("41 29 3a 00 00")
        if original.count(before) != 1:
            raise SystemExit("missing last-byte store in the full-page command")
        module.write_bytes(original.replace(before, bytes.fromhex("41 28 3a 00 00")))
        check_modes(module, 42, trap=False)
        changed = refusal_claim(module, table, 512, 42, [], growth=65536, budget=932)
        reject_replay(theory, changed, "a different unread byte at offset 65535", diagnostic="NoProofFound")


def check_remap_growth(theory):
    source = ROOT / "tests/wasm/replay_extend.rt"
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "extend.wasm"
        table = compile_projected(source, module, 512)
        timeline = """
timeline :
    let seen = Refusal.behavior program page_mapper launch in
    (duration ≡ 2126)
    × ((seen 344).ledger.asked mapped_bytes ≡ 0)
    × ((seen 345).ledger.asked mapped_bytes ≡ 65536)
    × ((seen 1190).ledger.asked mapped_bytes ≡ 65536)
    × ((seen 1191).ledger.asked mapped_bytes ≡ 131072)
    × ((seen 2127).ledger.asked mapped_bytes ≡ 131072)
    × ((seen 2127).ledger.refused_maps (λ _. true) ≡ 0)
timeline = (refl, refl, refl, refl, refl, refl, refl)
"""
        claim = verify_refusals(theory, module, table, 512, 42, [], growth=131072, budget=2126,
                                source=source, timeline=timeline)
        wrong = claim.replace("≡ Refusal.complete sizes 131072", "≡ Refusal.complete sizes 65536")
        reject_replay(theory, wrong, "a growth total omitting the remap request", "measured")


def check_remapping(theory):
    for name, steps, bases in [
            ("remap", 1077, [65536, 65536]),
            ("refused", 1057, [65536, 0]),
            ("move", 2365, [65536, 69632, 73728])]:
        source = ROOT / f"tests/wasm/replay_{name}.rt"
        with tempfile.TemporaryDirectory() as work:
            module = Path(work) / f"{name}.wasm"
            table = compile_projected(source, module, 512)
            verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            claim = replay_claim(module, table, 512, 42, budget=steps, override=bases)
            validate_claim(theory, module, claim, set(), {"before_exit"})
            if name in ("refused", "move"):
                verify_refusals(theory, module, table, 512, 42, [], growth=65536,
                                growth_budget="wasm", budget=steps, source=source)
            if name == "refused":
                continue
            if name == "remap":
                # The numeric address survives a shrink. The old pointer does not.
                [(main, payload)] = table.items()
                load = bytes([13, 0, 2, 6, 0, 0])
                if payload.count(load) != 1:
                    raise SystemExit("missing load through the remapped pointer")
                stale = {main: payload.replace(load, bytes([13, 0, 1, 6, 0, 0]))}
                reject_replay(theory, replay_claim(module, stale, 512, 42, budget=steps),
                              "the old pointer after an in-place remap")
                before, after = "20 00 42 20 42 10 10 04", "20 00 42 20 42 0f 10 04"
                change = "a remap to 15 bytes instead of 16"
            else:
                # Only copy the first byte. The exit is unchanged, but offset 24 is lost.
                before, after = "20 02 a7 fc 0a 00 00", "42 01 a7 fc 0a 00 00"
                change = "a remap that loses an unread byte"
            original = module.read_bytes()
            if original.count(bytes.fromhex(before)) != 1:
                raise SystemExit(f"missing instruction sequence in {name}")
            changed = module.with_name("changed.wasm")
            changed.write_bytes(original.replace(bytes.fromhex(before), bytes.fromhex(after)))
            check_modes(changed, 42, trap=False)
            reject_replay(theory, replay_claim(changed, table, 512, 42, budget=steps), change,
                          "compared" if name == "move" else "checked")


def check_methods(theory):
    cases = [("dispatch", 2, 87), ("method", 1, 73), ("generic_method", 1, 97),
             ("associated", 1, 67), ("supertrait", 2, 59)]
    with tempfile.TemporaryDirectory() as work:
        for name, count, steps in cases:
            source = ROOT / f"tests/wasm/replay_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 512)
            impls = [key for key, data in rows.items() if data[4] == 1]
            if len(impls) != count:
                raise SystemExit(f"missing or repeated impls for {name}")
            verify_statics(theory, module, table, rows, 512, 42, budget=steps, source=source)
            key = impls[0]
            if name == "dispatch":
                # Both methods return 21. Even the intermediate values match.
                body = module.read_bytes()
                call = bytes.fromhex("10 06 22 00")
                other = bytes.fromhex("10 05 22 00")
                if body.count(call) != 1 or body.count(other) != 1:
                    raise SystemExit("expected two distinct concrete method calls")
                module.write_bytes(body.replace(call, other))
                check_modes(module, 42, trap=False)
                reject_replay(theory, static_claim(module, table, rows, 512, 42),
                              "a different method with the same code and result")
                continue
            if name == "method":
                # The trait id follows the size and declaration tag.
                data = bytearray(rows[key])
                data[5] ^= 1
                rows[key] = bytes(data)
                change = "an impl for the wrong trait"
            elif name == "generic_method":
                # The selected method takes its first type from the impl
                # and the second from the call. Replace the first by Self.
                data = rows[key]
                if not data.endswith(bytes.fromhex("02 01 00 00 00 00")):
                    raise SystemExit("expected one generic argument supplied by the impl")
                rows[key] = data[:-1] + bytes([1])
                change = "a different type argument supplied by the impl"
            else:
                del rows[key]
                change = f"a missing impl for {name} lookup"
            reject_replay(theory, static_claim(module, table, rows, 512, 42), change)


def check_extension(theory, module, table, stack, statics=None, *, claim=None, outcome="exited",
                    growth_budget=None):
    main = next(iter(table))
    fresh = next(i for i in range(len(table) + 1) if i not in table)
    body = reference.literal(list(table.values())[-1])
    extended = f"compiler_source extended {main} {stack}"
    if claim is None:
        claim = (static_claim(module, table, statics, stack, 42) if statics
                 else replay_claim(module, table, stack, 42))
    if statics or growth_budget:
        extended = f"Statics.attach items ({extended})"
    observation = "Observation.Refines whole program launch"
    if growth_budget == "wasm":
        observation = "Refusal.Refines PageBudget.host_pages whole program page_mapper launch"
    # Give a copy of the last function a fresh ID. Check the original
    # simulation against the larger compiler-interpreted function table.
    claim = extension_claim(claim, main, stack, statics, outcome, growth_budget) + f"""
abbrev extended : Table
extended = ({fresh}, {body}) ∷ entries

abbrev whole : RattleBehavior.Behavior.Source
whole = {extended}

covered : Extension.Covers Reference.reference entries whole.program
{reference.UNFOLDING}
covered = {"(refl, " * len(table) + "tt" + ")" * len(table)}

whole_observation : {observation}
whole_observation = linkable whole.program (record {{
    declarations = refl;
    statics = refl;
    functions = Extension.includes Reference.reference entries whole.program covered;
}})
"""
    required = {"linkable", "inherits", "covered", "whole_observation"}
    if outcome == "diverges":
        claim = "from RattleGuarantees.Guarantee use Claim, IsCorrect\n" + claim + f"""
no_total {{κ μ}} : (contract : Claim {{κ, μ}}) → IsCorrect whole.program {main} contract
    → contract.total ≡ none
no_total contract correct = Contract.not_total program launch contract
    ((inherits {{κ, μ}}).given whole.program (record {{
        declarations = refl;
        statics = refl;
        functions = Extension.includes Reference.reference entries whole.program covered;
    }}) contract correct) certificate.refines.forever
"""
        required.add("no_total")
    validate_claim(theory, module, claim, {"RattleWasm.Extension", "RattleWasm.Contract"}, required)
    if growth_budget == "wasm":
        changed = claim.replace(observation, observation.replace("host_pages", "exact"))
        (theory / "Lib.antt").write_text(changed)
        reference.expect_failure(theory, "whole_observation")
        print("AnTT preserved the host page allowance and rejected a different budget after linking.")
        return
    if outcome == "diverges":
        changed = claim.replace(extended, f"compiler_source extended {fresh} {stack}")
        (theory / "Lib.antt").write_text(changed)
        reference.expect_failure(theory, "whole_observation")
        print("AnTT preserved divergence and rejected a different entry invocation.")
        return
    if statics:
        (theory / "Lib.antt").write_text(claim.replace("whole = Statics.attach items", "whole = Statics.attach []"))
        reference.expect_failure(theory, "whole_observation")
        print("AnTT accepted an extra definition and rejected removal of the statics.")
        return
    # Giving the same extra row the entry ID now shadows main. The
    # projected program and the emitted bytes have not changed.
    (theory / "Lib.antt").write_text(claim.replace(f"extended = ({fresh},", f"extended = ({main},"))
    reference.expect_failure(theory, "covered", "whole_observation")
    print("AnTT accepted an extra definition and rejected one that shadows main.")


def check_application(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        source = folder / "application.rt"
        module = folder / "app.wasm"
        options = ("--stack-size", "512", "--expect", "42", "--check-unit")
        certificates = []
        # Both applications have the same entry ID, name and exit byte.
        # The second has a different body and a valid checksum of its own.
        for body in ("42", "let x = 42u8; if x == 42 { 42 } else { 0 }"):
            source.write_text(f"fn main() -> u8 {{ {body} }}\n")
            verify_module("verify-mir", source, module, *options)
            check_modes(module, 42, trap=False)
            report = json.loads(module.with_suffix(".wasm.proof.json").read_bytes())
            if report.get("application_functions_checked") is not True:
                raise SystemExit("missing application function check")
            certificates.append(report["certificate"])
        verify_module("recheck-mir", source, module, *options)
        verify_module("recheck-mir", source, module, *options[:-1], error="proof report differs")
        rows = [next(line for line in text.splitlines() if line.startswith("application = "))
                for text in certificates]
        proof = theory / "Lib.antt"
        raw = bytearray(json.loads(rows[0].split(" = ")[1]))
        raw[-1] ^= 1
        name = "Application.Checked application " + reference.literal(b"application::main")
        proof.write_text(certificates[0].replace(rows[0], "application = " + reference.literal(raw)))
        reference.expect_failure(theory, "read_application", "matches", "application_observation")
        for before, after in [(rows[0], rows[1]),
                              (name, "Application.Checked application " + reference.literal(b"other::main"))]:
            if certificates[0].count(before) != 1 or before == after:
                raise SystemExit("missing application MIR mutation")
            proof.write_text(certificates[0].replace(before, after))
            reference.expect_failure(theory, "matches", "application_observation")
        print("AnTT rejected a changed application body, checksum and entry name.")


def check_linked_units():
    cases = [
        ("static", 512, 3, ["--expect", "42"]),
        ("static_record", 512, 3, ["--expect", "42"]),
        ("static_loop", 32, 1, ["--cycle", "9", "2"]),
        ("tree", 48, 0, ["--overflow", "--summarize", "--fuel", "78"]),
        ("recursive_store", 80, 0, ["--expect", "42", "--summarize", "--fuel", "181"]),
        ("indexed_store", 48, 0, ["--overflow", "--summarize", "--fuel", "114"]),
        ("paired_store", 80, 0, ["--expect", "42", "--summarize", "--fuel", "300"]),
        ("pages", 512, 0, ["--expect", "42", "--growth-bytes", "65536", "--growth-budget", "wasm",
                           "--fuel", "964"]),
    ]
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        (folder / "BUILD.bazel").write_text("".join(
            f'rattle_binary(name = "{name}", root = "{name}.rt")\n' for name, *_ in cases))
        for name, stack, count, flags in cases:
            target = f"{folder}:{name}"
            module = folder / f"{name}.wasm"
            options = ["--stack-size", str(stack), "--link-units", *flags]
            (folder / f"{name}.rt").write_bytes((ROOT / f"tests/wasm/replay_{name}.rt").read_bytes())
            verify_module("verify-mir", target, module, *options)
            check_ordinary(module, stack, target)
            report = json.loads(module.with_suffix(".wasm.proof.json").read_bytes())
            if (report.get("linked_mir_units") != [f"{name}.mir"] or report.get("linked_declarations") != count
                    or "native_inherits {κ μ} : Native.Inherits " not in report["certificate"]
                    or report.get("application_contract_checked") or report["source_contracts_checked"]):
                raise SystemExit(f"wrong linked scope for {name}")
            if name == "static_record":
                # The unit also defines an impl missing from the projection.
                if "projected_impls" in report or report["projected_types"] != 1:
                    raise SystemExit("expected an extra impl outside the projection")
                verify_module("recheck-mir", target, module, *options)
            if "--cycle" in flags:
                check_silence(module, None, 9, 2)
            elif "--overflow" in flags:
                check_modes(module, 134, trap=True)
            else:
                check_modes(module, 42, trap=False)
            print(f"Checked the linked MIR for {name} with {count} declaration(s).")


def check_linux_inputs(theory, module, certificate):
    # Include an empty argument, the high byte and an environment variable.
    example = """
abbrev given : Inputs
given = record { arguments = [ [ 97 ], [], [ 255 ] ]; environment = [ [ 88, 61, 49 ] ] }

given_ok : are_possible given ≡ true
given_ok = refl

with_input :
    Observation.Refines (linux_source given) program launch
    × Contract.Every (PureLinux.total 42 given) (Observation.behavior program launch)
with_input = (linux_observation given given_ok, linux_kept given given_ok)
"""
    proof = theory / "Lib.antt"
    proof.write_text(certificate + example)
    check(theory, {"WasmCertificate", "RattleWasm.InputPlace", "RattleWasm.PureLinux", "RattleWasm.PureTrace"})
    # A NUL inside an argument violates the Linux loader's input predicate.
    proof.write_text(certificate + example.replace("[ 255 ]", "[ 0 ]"))
    reference.expect_failure(theory, "given_ok", "with_input")
    for mode, command in mode_commands(module):
        run = subprocess.run([*command[:-1], "--env", "X=1", command[-1], "a", "", "bc"],
                             capture_output=True, timeout=60)
        if run.returncode != 42 or run.stdout or run.stderr:
            raise SystemExit(f"unexpected {mode} outcome with arguments and environment: {run}")


def check_native_contract(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        (folder / "BUILD.bazel").write_text("""
rattle_library(name = "leaf", root = "leaf.rt")
rattle_binary(name = "caller", root = "caller.rt", deps = [":leaf"])
rattle_binary(name = "branches", root = "branches.rt")
""")
        (folder / "caller.rt").write_text("""
fn identity<T>(it: T) -> T { it }

fn main() -> u8 {
    let mut i = 0u32;
    while i < 3 { i += 1; }
    identity(leaf::visit(i)) + 2
}
""")
        leaf = folder / "leaf.rt"
        leaf.write_text("pub fn visit(n: u32) -> u8 { if n == 0 { 40 } else { visit(n - 1) } }\n")
        source = f"{folder}:caller"
        module = folder / "caller.wasm"
        options = ("--stack-size", "512", "--expect", "42", "--prove-total", "42")
        evidence = module.with_suffix(".wasm.proof.json")
        verify_module("verify-mir", source, module, *options)
        verify_module("recheck-mir", source, module, *options)
        check_ordinary(module, 512, source)
        check_modes(module, 42, trap=False)
        report = json.loads(evidence.read_bytes())
        if (report.get("linked_mir_units") != ["leaf.mir", "caller.mir"]
                or report.get("application_contract_checked") is not True
                or report.get("linux_mir_execution_checked") is not True
                or report.get("linux_mir_contract_checked") is not True
                or report.get("total_return") != 42 or report["source_contracts_checked"]):
            raise SystemExit("missing native MIR contract for the two linked units")
        check_linux_inputs(theory, module, report["certificate"])
        # A different valid dependency keeps the same signature and result.
        # Neither the caller nor the replay proof of the original exit changes.
        leaf.write_text("pub fn visit(n: u32) -> u8 { if n == 0 { 40 } else { 40 } }\n")
        verify_module("verify-mir", source, module, *options)
        check_modes(module, 42, trap=False)
        lines = [next(row for row in item["certificate"].splitlines() if row.startswith("dependencies = "))
                 for item in (report, json.loads(evidence.read_bytes()))]
        (theory / "Lib.antt").write_text(report["certificate"].replace(*lines))
        reference.expect_failure(theory, "included", "linux_observation", "linux_inherits", "linux_kept",
                                 branches={"native_observation": "included", "native_inherits": "included",
                                           "kept": "native_inherits"})

        # A pure module with no allocator can be charged under either page budget.
        for basis in ("mir", "wasm"):
            verify_module("verify-mir", source, module, *options, "--growth-bytes", "0", "--growth-budget", basis)
            charged = json.loads(evidence.read_bytes())
            if (charged.get("linux_mir_execution_checked") is not True
                    or charged.get("growth_budget") != basis or charged.get("memory_grow_bytes") != 0
                    or "page_mapper = (none, none)" not in charged["certificate"]):
                raise SystemExit(f"missing Linux execution with the {basis} budget")
            check_modes(module, 42, trap=False)

        # A guard refusal satisfies the resource part of the contract. The
        # MIR proof still has to compute the right return byte independently.
        (folder / "branches.rt").write_bytes((ROOT / "tests/wasm/replay_branches.rt").read_bytes())
        source = f"{folder}:branches"
        options = ("--stack-size", "32", "--overflow", "--summarize", "--prove-total", "42")
        verify_module("verify-mir", source, module, *options)
        check_ordinary(module, 32, source)
        check_modes(module, 134, trap=True)
        saved = module.read_bytes(), evidence.read_bytes()
        verify_module("verify-mir", source, module, *options[:-1], "41", error="TypeMismatch: in `verified`")
        if saved != (module.read_bytes(), evidence.read_bytes()):
            raise SystemExit("a rejected contract changed the saved module or proof")
        print("AnTT transferred a total contract across a loop, generic call, linked recursion and refusal.")


def check_indirect(theory):
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "indirect.wasm"
        for name, steps in [("indirect_mem", 123), ("indirect", 107), ("indirect_empty", 61)]:
            source = ROOT / f"tests/wasm/replay_{name}.rt"
            table = compile_projected(source, module, 512)
            verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            if name == "indirect_mem":
                continue
            # Change only the selector in the callee, after the argument
            # check. Keep the table, type index and passed pointer intact.
            original = module.read_bytes()
            before = bytes.fromhex("20 00 a7 11 02 00")
            if original.count(before) != 1:
                raise SystemExit("missing call_indirect selector")
            if name == "indirect":
                check_extension(theory, module, table, 512)
                module.write_bytes(original.replace(before, bytes.fromhex("42 01") + before[2:]))
                check_modes(module, 42, trap=False)
                reject_replay(theory, replay_claim(module, table, 512, 42, budget=steps),
                              "calling the first function twice with identical results")
                continue
            for slot, reason in [(0, b"uninitialized element"), (2, b"indirect call type mismatch"),
                                 (3, b"undefined element")]:
                module.write_bytes(original.replace(before, bytes([0x42, slot]) + before[2:]))
                for mode, result in run_modes(module):
                    if result.returncode != 134 or b"execution failed: " + reason not in result.stdout + result.stderr:
                        raise SystemExit(f"unexpected {mode} outcome for table slot {slot}: {result}")
                # This is a machine trap, not evidence for a MIR stack refusal.
                _, _, _, header = command_input(module, table, 512)
                claim = "from RattleWasm.Execution use trap\n" + header + """
before : outcome (run program 28 launch) ≡ none
before = refl

failed : outcome (run program 29 launch) ≡ some trap
failed = refl
"""
                (theory / "Lib.antt").write_text(claim)
                report = check(theory, reference.REFERENCE | {"WasmCertificate", "RattleWasm.Link"}, declared=True)
                if not {"aligned", "encoded", "before", "failed"} <= set(report["declared"]["WasmCertificate"]):
                    raise SystemExit("missing indirect trap checks")
                print(f"AnTT and WasmEdge trap at the indirect call for slot {slot}.")


def check_function_pointers(theory):
    check_indirect(theory)
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "address.wasm"
        source = ROOT / "tests/wasm/replay_function.rt"
        table = compile_projected(source, module, 512)
        if len(table) != 4:
            raise SystemExit("expected the address-only first function and three direct targets")
        verify_replay(theory, module, table, 512, 42, exact=118, source=source)
        body = module.read_bytes()
        # Both arguments have the same signature and take ignores them.
        # Even a valid nonzero slot must name the right MIR instance.
        for before, after, lemma in [
                ("42 02 10 04", "42 01 10 04", "checked"),
                ("41 01 0b 02 03 05", "41 01 0b 02 05 03", "encoded")]:
            if body.count(bytes.fromhex(before)) != 1:
                raise SystemExit("missing function address or element segment")
            module.write_bytes(body.replace(bytes.fromhex(before), bytes.fromhex(after)))
            check_modes(module, 42, trap=False)
            reject_replay(theory, replay_claim(module, table, 512, 42),
                          "a different function of the same type", lemma)

        source = ROOT / "tests/wasm/replay_cold_function.rt"
        table, rows = compile_tables(source, module, 512)
        verify_statics(theory, module, table, rows, 512, 42, budget=50, source=source)
        body = module.read_bytes()
        # The inactive arm takes target's address. Neither a sample exit
        # nor just the executed calls can detect substituting answer.
        before = bytes.fromhex("41 01 0b 01 04")
        if body.count(before) != 1:
            raise SystemExit("missing the inactive arm's element segment")
        module.write_bytes(body.replace(before, bytes.fromhex("41 01 0b 01 03")))
        check_modes(module, 42, trap=False)
        (theory / "Lib.antt").write_text(static_claim(module, table, rows, 512, 42))
        reference.expect_failure(theory, "encoded", "sample")
        print("AnTT rejected the changed element in the inactive branch.")


def check_instances(theory):
    check_function_pointers(theory)
    check_methods(theory)
    # Keep the byte result and the Wasm signature unchanged. The two
    # identity instances have the very same body. Both pointer helpers
    # compute the same address for the arguments used here.
    cases = [
        ("generic", 109, 3, "41 2a 10 05", "41 2a 10 06", 1, "identity<u32> in place of identity<u8>"),
        ("pointer", 132, 4, "42 04 7e", "42 02 7e", 2, "a two-byte stride in both u32 pointer helpers"),
        ("mapped_ptr", 1348, 4, "10 10", "10 04", 1, "the mutable helper in place of the const helper"),
    ]
    for name, steps, count, original, replacement, occurrences, change in cases:
        source = ROOT / f"tests/wasm/replay_{name}.rt"
        with tempfile.TemporaryDirectory() as work:
            module = Path(work) / f"{name}.wasm"
            table = compile_projected(source, module, 512)
            if len(table) != count:
                raise SystemExit(f"unexpected number of generic declarations for {name}")
            if name == "mapped_ptr":
                verify_refusals(theory, module, table, 512, 42, [], growth=65536, growth_budget="wasm",
                                budget=steps, source=source)
            else:
                verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            body = module.read_bytes()
            before = bytes.fromhex(original)
            if body.count(before) != occurrences:
                raise SystemExit(f"unexpected instruction sequence for {name}")
            module.write_bytes(body.replace(before, bytes.fromhex(replacement)))
            check_modes(module, 42, trap=False)
            # The mutable helper takes additional instructions. Leave room
            # to prove the changed exit independently of the call mismatch.
            reject_replay(theory, replay_claim(module, table, 512, 42, budget=steps + 16), change)


def check_raw_places(theory):
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "pointers.wasm"
        source = ROOT / "tests/wasm/replay_exposed.rt"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, exact=92, source=source)
        # addr returns the same integer as expose_provenance but leaves
        # no block for the cast back to a pointer to discover.
        [(main, payload)] = table.items()
        expose = bytes.fromhex("1b 0d 02 02 00 00 00")
        if payload.count(expose) != 1:
            raise SystemExit("missing address exposure")
        hidden = {main: payload.replace(expose, bytes.fromhex("1b 0b 02 02 00 00 00"))}
        reject_replay(theory, replay_claim(module, hidden, 512, 42), "an address without exposed provenance")

        source = ROOT / "tests/wasm/replay_unaligned.rt"
        table = compile_projected(source, module, 512)
        verify_replay(theory, module, table, 512, 42, exact=136, source=source)
        aligned = Path(work) / "aligned.rt"
        aligned.write_text(source.read_text().replace("load_unaligned(q)", "load(q)"))
        other = Path(work) / "aligned.wasm"
        stricter = compile_projected(aligned, other, 512)
        check_modes(other, 42, trap=False)
        reject_replay(theory, replay_claim(module, stricter, 512, 42), "an aligned MIR load at offset one")


def check_switches(theory):
    with tempfile.TemporaryDirectory() as work:
        for name, steps in [("opt", 69), ("option_at", 75), ("niche", 106),
                            ("dense", 164), ("dense64", 92), ("fold", 41),
                            ("foldcmp", 41), ("reassigned", 83)]:
            source = ROOT / f"tests/wasm/replay_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 512)
            if rows:
                verify_statics(theory, module, table, rows, 512, 42, budget=steps, source=source)
            else:
                verify_replay(theory, module, table, 512, 42, budget=steps, exact=steps, source=source)
            if name != "dense":
                continue
            # Key 13 normally calls other(). Direct the table entry to
            # the default arm, which returns the same byte without a call.
            body = module.read_bytes()
            targets = bytes.fromhex("0e 05 00 03 00 01 02 03")
            if body.count(targets) != 1:
                raise SystemExit("expected a branch table with a hole at 11")
            module.write_bytes(body.replace(targets, bytes.fromhex("0e 05 00 03 00 03 02 03")))
            check_modes(module, 42, trap=False)
            reject_replay(theory, replay_claim(module, table, 512, 42),
                          "a branch table bypassing the selected arm's call")


def check_atomics(theory):
    with tempfile.TemporaryDirectory() as work:
        for name, ticks in [("bytes", 90), ("seq", 147), ("swap", 105), ("add", 105), ("cas", 239)]:
            source = ROOT / f"tests/wasm/replay_atomic_{name}.rt"
            module = Path(work) / f"{name}.wasm"
            table, rows = compile_tables(source, module, 512)
            verify_statics(theory, module, table, rows, 512, 42, budget=ticks, source=source)
            if name != "add":
                continue

            # All high bytes are zero, so a half-width access on either
            # side of the update still returns 20 and leaves 22 in memory.
            body = module.read_bytes()
            for before, after, label in [
                    ("28 02 00", "2f 01 00", "load"),
                    ("36 02 00", "3b 01 00", "store")]:
                old, new = bytes.fromhex(before), bytes.fromhex(after)
                # The two ordering branches in fetch_add precede the
                # ordinary load helper, which must stay unchanged.
                if body.count(old) != (4 if label == "load" else 2):
                    raise SystemExit(f"unexpected word {label} count")
                module.write_bytes(body.replace(old, new, 2))
                check_modes(module, 42, trap=False)
                reject_replay(theory, static_claim(module, table, rows, 512, 42),
                              f"a short atomic {label}")


def check_records(theory):
    check_thread_locals(theory)
    check_atomics(theory)
    check_switches(theory)
    with tempfile.TemporaryDirectory() as work:
        module = Path(work) / "record.wasm"
        for name, count, steps in [("record", 1, 65), ("static_record", 2, 39),
                                   ("nested", 2, 81), ("layout", 2, 28), ("mapped_record", 2, 1312)]:
            source = ROOT / f"tests/wasm/replay_{name}.rt"
            table, rows = compile_tables(source, module, 512)
            if len(rows) != count:
                raise SystemExit(f"missing or repeated declarations for {name}")
            if name == "mapped_record":
                verify_refusals(theory, module, table, 512, 42, [], growth=65536, growth_budget="wasm",
                                budget=steps, source=source, statics=rows)
                continue
            verify_statics(theory, module, table, rows, 512, 42, budget=steps, source=source)
            if name == "layout":
                # Only Row is named by main. The field type Payload<u32>
                # is reachable through Row's own generic terms.
                key, payload = next(iter(rows.items()))
                try:
                    projected_tables(json.dumps(["static", key, list(payload)]))
                except ValueError as error:
                    if "unexpected packed declaration tag" not in str(error):
                        raise
                else:
                    raise SystemExit("accepted a type labeled as a static")
                rows.popitem()
                reject_replay(theory, static_claim(module, table, rows, 512, 42),
                              "a missing nested definition in size_of and align_of")
            elif name in ("record", "static_record"):
                # The compiler stored the u32 before the u8. Alter the
                # declaration alone, preserving the field types and code.
                key = next(iter(rows))
                order = bytes.fromhex("03 02 00 00 00 01 00")
                if rows[key].count(order) != 1:
                    raise SystemExit("missing reordered fields in Record")
                rows[key] = rows[key].replace(order, order[:-2] + bytes([0, 1]))
                claim = static_claim(module, table, rows, 512, 42)
                if name == "record":
                    reject_replay(theory, claim, "a different stack field order")
                else:
                    (theory / "Lib.antt").write_text(claim.split("abbrev launch : State")[0])
                    reference.expect_failure(theory, "agrees")
                    print("AnTT rejected a different field order in the static initializer.")


def check_replays(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        module, table = build(folder, DYNAMIC_POINTER_SOURCE, 64, name="dynamic", functions=1)
        verify_replay(theory, module, table, 64, 42, exact=101, pinned=True)
        shifted = DYNAMIC_POINTER_SOURCE.replace("delta = 1", "delta = 6")
        other, mir = build(folder, shifted, 64, name="shifted", functions=1)
        verify_replay(theory, other, mir, 64, 42, exact=101)
        reject_replay(theory, replay_claim(other, table, 64, 42), "a different Wasm index")
        reject_replay(theory, replay_claim(module, mir, 64, 42), "a different MIR index")
        zero, mir = build(folder, shifted.replace("= 42", "= 0"), 64, name="zero", functions=1)
        verify_replay(theory, zero, mir, 64, 0, exact=104)
        # Every byte is zero here. An incorrect base still changes the effective address.
        reject_replay(theory, replay_claim(zero, mir, 64, 0, override=[1073]), "shifted storage")

    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        # Both call targets, including the self call, are present in every file.
        for value, target, ticks, expected in [(0, 0, 89, 42), (3, 2, 63, 38), (2, 2, 147, 42)]:
            text = TREE_SOURCE.replace("= 2u32", f"= {value}u32").replace("*w == 2", f"*w == {target}")
            module, table = build(folder, text, 64, name=f"tree{value}", functions=3)
            verify_replay(theory, module, table, 64, expected, exact=ticks)
        (theory / "Lib.antt").write_text(replay_claim(module, table, 64, 42, budget=146))
        reference.expect_failure(theory, "observed", "certificate", "sample")
        print("AnTT rejected the budget one step before termination.")
        reject_replay(theory, replay_claim(module, table, 64, 42, override=[1072, 1072]),
                      "overlapping caller allocations")
        _, changed = build(folder, text.replace("n - 1", "n - 2"), 64, name="shorter", functions=3)
        reject_replay(theory, replay_claim(module, changed, 64, 42),
                      "a different recursive call argument")
        # Alter the unused arm of the file only. The executed path is unchanged.
        body = module.read_bytes()
        original = b"\x41\x25\x0f\x00"
        if body.count(original) != 1:
            raise ValueError("ambiguous unused function body")
        edited = body.replace(original, b"\x41\x26\x0f\x00")
        claim = replay_claim(module, table, 64, 42)
        reject_replay(theory, claim.replace(reference.literal(body), reference.literal(edited)),
                      "a changed inactive function", "encoded")

    # Every recursive frame has two live slots. The child allocates
    # below its callers and the caller reads its own tag after return.
    with tempfile.TemporaryDirectory() as work:
        text = """fn descend(n: u32) -> u8 {
    let mut tag = 1u8;
    let mut number = n;
    let t = &mut tag;
    let p = &mut number;
    let value = if *p == 0 { 39 } else { descend(*p - 1) };
    value + *t
}

fn main() -> u8 {
    descend(2)
}
"""
        for stack, expected in [(64, 42), (48, "overflow")]:
            module, table = build(Path(work), text, stack, name="frames", functions=2)
            verify_replay(theory, module, table, stack, expected)

    with tempfile.TemporaryDirectory() as work:
        # A loop with silent MIR choices and two-argument helpers uses the
        # same replay proof as memory, branching and recursive calls.
        module, table = build(Path(work), Caller().source(7), 32)
        verify_replay(theory, module, table, 32, 42, exact=314)


def exercise(theory, folder, x, stack, expected, caller=Caller(), *, exact_steps=None):
    module, table = build(folder, caller.source(x), stack)
    check_ordinary(module, stack)
    (theory / "Lib.antt").write_text(model(module, table, x, stack, expected, caller, exact_steps))
    report = check(theory, SCALAR | reference.REFERENCE | {"WasmCertificate"}, declared=True)
    required = {"aligned", "encoded", "linked", "mir_main", "count_call", "executed"}
    required.update({"certificate", "sample"} if stack >= 32 else {"guard_trap"})
    if exact_steps is not None:
        required.add("before_exit")
    missing = required - set(report["declared"]["WasmCertificate"])
    if missing:
        raise SystemExit(f"missing checks for {caller.expression(x)}: {sorted(missing)}")
    check_modes(module, expected, trap=stack < 32)
    print(f"Codegen, AnTT and WasmEdge agree for {caller.expression(x)}, stack {stack}, exit {expected}.")
    return module, table


def reject(theory, module, table, change, lemma, *dependent, caller=Caller()):
    # Bounded execution must still check. Require the exact failure and
    # every skipped dependent up through the observable behavior.
    (theory / "Lib.antt").write_text(model(module, table, 2, 32, 0, caller))
    reference.expect_failure(theory, lemma, *dependent, "certificate", "sample")
    print(f"AnTT rejected {change} at {lemma} despite the matching sample exit.")


def reject_changed_site(theory, module, table, before, after, lemma, *dependent, caller=Caller()):
    # Each source edit preserves the sample exit. Cross the two builds
    # to isolate the MIR check from the instruction proof and vice versa.
    with tempfile.TemporaryDirectory() as work:
        source = caller.source(2)
        if source.count(before) != 1:
            raise ValueError(f"ambiguous change to {before}")
        changed = source.replace(before, after)
        other, mir = build(Path(work), changed, 32)
        reject(theory, other, table, f"Wasm for {after}", lemma, *dependent, caller=caller)
        if lemma == "linked":
            reject(theory, module, mir, f"MIR for {after}", "mir_main", caller=caller)
        else:
            reject(theory, module, mir, f"MIR for {after}", "mir_root", "count_call", caller=caller)


def check_chains(theory):
    # count(2) = 4, count(4 + 1) = 30. Both frames fit exactly even when
    # the caller alternates between the loop and the binary helpers.
    stages = (("add", 1), ("count", None), ("mul", 3))
    direct = Caller(stages, "!=", 90, 17, 255, "direct")
    for x, stack, expected, caller in [
        (2, 32, 255, direct), (1, 32, 17, direct), (2, 16, 134, direct),
        (2, 32, 42, Caller((("count", None),), "<", 13, returns="early")),
        (7, 32, 0, Caller((("sub", 247), ("mul", 2)), "<", 2)),
        (0, 32, 42, Caller((("add", 4294967295),), "==", 0)),
        # proc_exit(134) and a stack trap share the process status.
        (0, 32, 134, Caller((("sub", 1),), "==", 0, hit=134, returns="early")),
    ]:
        with tempfile.TemporaryDirectory() as work:
            exercise(theory, Path(work), x, stack, expected, caller)

    caller = Caller(stages, "==", 42, returns="early")
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        # The zero exit uses all 23 steps in finish. Check both sides
        # of the resulting bound, independently of the call proof.
        module, table = exercise(theory, folder, 2, 32, 0, caller, exact_steps=360)
        for before, after in [("wrapping_add(1)", "wrapping_add(2)"), ("== 42", "< 42"),
                              ("return 42", "return 43")]:
            reject_changed_site(theory, module, table, before, after, "linked", caller=caller)

        # Feed the second count from temporary 5 instead of 4. Both are
        # initialized and neither value makes the final comparison true.
        main, root, *_ = table
        prefix = root.to_bytes(8, "little") + bytes([0, 2, 2, 0, 0, 0, 0])
        before = prefix + bytes([4])
        if table[main].count(before) != 1:
            raise ValueError("ambiguous forwarded MIR operand")
        changed = {**table, main: table[main].replace(before, prefix + bytes([5]))}
        reject(theory, module, changed, "forwarded MIR operand", "mir_main", caller=caller)

        # A tee to the wrong slot still forwards the operand on the stack.
        body = module.read_bytes()
        tee = b"\x22\x01\x10"
        if body.count(tee) != 1:
            raise ValueError("ambiguous forwarding tee")
        other = folder / "wrong-slot.wasm"
        other.write_bytes(body.replace(tee, b"\x22\x00\x10"))
        reject(theory, other, table, "forwarding tee", "linked", caller=caller)


def reject_changed_mir(theory, module, table):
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
        reject(theory, module, changed, change, lemma, *dependent)


def reject_changed_file(theory, module, table):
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
            reject(theory, other, table, change, lemma)
        other.write_bytes(body + b"\x00\x01\x00")
        reject(theory, other, table, "extra custom section", "encoded")


def reject_changed_meaning(theory, module, table):
    # Only the private copy of the compiler's semantics changes. Both the
    # scalar proof and the independent execution must still check.
    meaning = theory.parent / "Rattle-mir-specs/src/Meaning.antt"
    original = meaning.read_text()
    before = "binary_op_of BinaryOp.Lt = Syntax.lt"
    if original.count(before) != 1:
        raise ValueError("ambiguous MIR comparison mapping")
    try:
        meaning.write_text(original.replace(before, "binary_op_of BinaryOp.Lt = Syntax.eq"))
        reject(theory, module, table, "compiler MIR comparison mapping", "aligned")
    finally:
        meaning.write_text(original)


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


def assemble_memory(folder, kind, body):
    module = folder / f"{kind}.wasm"
    wat = f"""(module
      (type (func))
      (type (func (param i32)))
      (import "wasi_snapshot_preview1" "proc_exit" (func (type 1)))
      (table 1 1 funcref)
      (memory (export "memory") 1)
      (global (mut i32) (i32.const 1040))
      (global (mut i32) (i32.const 1024))
      (func (export "_start") (type 0)
        {body} call 0))"""
    subprocess.run(["wat2wasm", "-", "-o", module], input=wat, text=True, check=True)
    return module


def check_access(theory, folder, kind, body, expected):
    # The MIR path starts at a plain store request. The AnTT image also
    # specifies the three constants that precede it in _start.
    module = assemble_memory(folder, kind, f"i32.const 2 i32.const 3 {body}")
    claim = f"{kind.title()}Check"
    (theory / "Lib.antt").write_text(f"""from RattleWasm.Checks use {claim}, {kind}_path
from std.List use [], ◌∷◌
from std.Path use refl

checked : {claim} {reference.literal(module.read_bytes())}
checked = record {{ encoded = refl; executes = refl; path = {kind}_path }}
""")
    report = check(theory, {"RattleWasm.ByteAccess", "RattleWasm.Word", "RattleWasm.Checks",
                            "WasmCertificate"}, declared=True)
    if "checked" not in report["declared"]["WasmCertificate"]:
        raise SystemExit(f"missing {kind} execution proof")
    for mode, result in run_modes(module):
        if result.returncode != expected or result.stdout or result.stderr:
            raise SystemExit(f"unexpected {kind} access in {mode}: {result}")
    print(f"AnTT and WasmEdge agree on the {kind} fixture in all three modes, exit {expected}.")


def check_growth(theory, folder):
    fresh = assemble_memory(folder, "fresh", """
        memory.size memory.grow i32.const 65536 i32.mul i32.load8_u offset=65535 i32.eqz""")
    boundary = assemble_memory(folder, "boundary", """
        i32.const 65535 i32.const 42 i32.store8
        i32.const 1 memory.grow i32.const 1 i32.eq
        i32.const 0 memory.grow i32.const 2 i32.eq i32.and
        i32.const -1 memory.grow i32.const -1 i32.eq i32.and
        memory.size i32.const 2 i32.eq i32.and
        i32.const 65535 i32.load8_u i32.mul""")
    if disassemble(fresh)[4][1][:2] != ["memory_size", "memory_grow"]:
        raise SystemExit("lost the memory index or page operations in disassembly")
    (theory / "Lib.antt").write_text(f"""from RattleWasm.GrowthCheck use Boundary, Check, path
from std.List use [], ◌∷◌
from std.Path use refl

fresh : Check {reference.literal(fresh.read_bytes())}
fresh = record {{ encoded = refl; executes = refl; matches = path }}

boundary : Boundary {reference.literal(boundary.read_bytes())}
boundary = record {{ encoded = refl; executes = refl }}
""")
    report = check(theory, {"RattleWasm.Growth", "RattleWasm.GrowthCheck", "WasmCertificate"}, declared=True)
    if not {"fresh", "boundary"} <= set(report["declared"]["WasmCertificate"]):
        raise SystemExit("missing growth execution proof")
    check_modes(fresh, 1, trap=False)
    check_modes(boundary, 42, trap=False)
    print("AnTT and WasmEdge agree on fresh pages, zero growth and memory32 refusal in all three modes.")


def check_accesses(theory):
    with tempfile.TemporaryDirectory() as work:
        check_growth(theory, Path(work))
        check_access(theory, Path(work), "byte",
                     "i32.const 263 i32.store8 offset=1 i32.load8_u offset=2", 7)
        check_access(theory, Path(work), "word",
                     "i32.const 0x89abcdef i32.store offset=2 align=1 i32.load offset=3 align=1 "
                     "i32.const 0x89abcdef i32.eq", 1)


def nested_steps(stack, expected):
    # Check the precise boundary on concrete builds independently of the
    # symbolic upper bound. Both guard traps and proc_exit(134) are distinct.
    if stack < 32:
        steps = 8 if stack < 16 else 23
        end = "trap"
    else:
        steps = 82 if expected == 0 else 79
        end = f"(Status.expected {1024 + stack} {expected})"
    return f"""
before_exit : outcome (run (image test) {steps - 1} (initial (image test) 4 {stack})) ≡ none
before_exit = refl

exact_exit : outcome (run (image test) {steps} (initial (image test) 4 {stack})) ≡ some {end}
exact_exit = refl
"""


def frame_claim(module, table, stack, model, arguments, rule, expected, definitions=""):
    entry, evidence = arguments, "mir_main"
    if model == "Nested":
        main, inner = table
        entry += f" {inner}"
        rule += f" {inner}"
        evidence += " mir_inner"
        root, fuel, minimum = 4, 23, 32
        definitions = f"""from RattleWasm.Nested use binary as command_binary
use RattleWasm.SlotMir
use RattleWasm.Status
from std.Option use none
{definitions}
"""
        helper = f"""
mir_inner : lookup entries {inner} ≡ some (SlotMir.entry test.first test.value)
mir_inner = refl
"""
    else:
        main, = table
        root, fuel, minimum = 3, 8, 16
        definitions = f"from RattleWasm.Module use command_binary\n{definitions}"
        helper = ""
    text = reference.IMPORTS + f"""from RattleWasm.Command use initial
from RattleWasm.Execution use outcome, trap
from RattleWasm.Machine use run
from RattleWasm.Module use Bytes
from RattleWasm.Packed use lookup
from RattleWasm.{model} use Certificate, image, prove, short
from RattleWasm.{model}Mir use entry
from RattleWasmReference use same_source, source
from std.List use [], ◌∷◌
from std.Option use some
from std.Path use refl, subst, ◌≡◌
{definitions}
""" + reference.alignment(table) + f"""
abbrev file : Bytes
file = {reference.literal(module.read_bytes())}

abbrev crate : Bytes
crate = {reference.literal(module.stem.encode())}

mir_main : lookup entries {main} ≡ some (entry {entry})
mir_main = refl
{helper}

encoded : file ≡ command_binary crate {1024 + stack} (image {arguments})
encoded = refl

"""
    if model == "Nested":
        text += nested_steps(stack, expected)
    if stack < minimum:
        return text + f"""
guard_trap : outcome (run (image {arguments}) {fuel} (initial (image {arguments}) {root} {stack})) ≡ some trap
guard_trap = short {stack} {arguments} omega
"""
    return text + f"""
certificate : Certificate file crate (source entries {main} {stack}) {stack} {arguments}
certificate =
    subst (λ src. Certificate file crate src {stack} {arguments}) (same_source entries {main} {stack} aligned)
      (prove {stack} omega omega {rule} file crate entries {main} {evidence} encoded)

sample : certificate.refines.code ≡ {expected}
sample = certificate.status
"""


def slot_claim(module, table, a, b, stack):
    return frame_claim(module, table, stack, "Slot", f"{a} {b}", f"{a} {b} omega omega", b)


def tag_claim(model, module, table, stack, tag, first, value, target):
    definitions = f"""from RattleWasm.{model}Mir use Test

abbrev test : Test
test = record {{
  tag = {tag}; first = {first}; value = {value}; target = {target};
  byte = omega; initial = omega; written = omega; compared = omega;
}}
"""
    expected = tag if value == target else 0
    rule = "omega test" if model == "Pair" else "test"
    return frame_claim(module, table, stack, model, "test", rule, expected, definitions)


def check_frame(theory, module, stack, model, claim, expected):
    check_ordinary(module, stack)
    (theory / "Lib.antt").write_text(claim)
    report = check(theory, reference.REFERENCE | {
        "WasmCertificate", f"RattleWasm.{model}", f"RattleWasm.{model}Mir", "RattleWasm.StackFrame",
        "RattleWasm.ByteAccess", "RattleWasm.Simulation",
    }, declared=True)
    trap = stack < (32 if model == "Nested" else 16)
    required = {"aligned", "mir_main", "encoded"}
    if model == "Nested":
        required.update({"mir_inner", "before_exit", "exact_exit"})
    required.update({"guard_trap"} if trap else {"certificate", "sample"})
    missing = required - set(report["declared"]["WasmCertificate"])
    if missing:
        raise SystemExit(f"missing stack slot proofs: {sorted(missing)}")
    check_modes(module, 134 if trap else expected, trap=trap)


def exercise_slot(theory, folder, a, b, stack):
    folder.mkdir()
    text = f"""fn main() -> u8 {{
    let mut slot = {a}u8;
    let ptr = &mut slot;
    *ptr = {b};
    *ptr
}}
"""
    module, table = build(folder, text, stack, name="slot", functions=1)
    check_frame(theory, module, stack, "Slot", slot_claim(module, table, a, b, stack), b)
    print(f"AnTT and all three WasmEdge modes agree on the compiled slot {a} -> {b}, stack {stack}.")
    return module, table


def check_slot(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        module, table = exercise_slot(theory, folder / "first", 7, 42, 32)
        other, changed = exercise_slot(theory, folder / "second", 8, 42, 32)
        # Cross two builds whose overwritten initializers cannot affect the exit.
        proof = theory / "Lib.antt"
        proof.write_text(slot_claim(module, changed, 7, 42, 32))
        reference.expect_failure(theory, "mir_main", "certificate", "sample")
        proof.write_text(slot_claim(other, table, 7, 42, 32))
        reference.expect_failure(theory, "encoded", "certificate", "sample")
        print("AnTT rejected both mismatches of the overwritten initializer.")
        exercise_slot(theory, folder / "minimum", 255, 0, 16)
        exercise_slot(theory, folder / "two-pages", 0, 255, 65536)
        exercise_slot(theory, folder / "short", 7, 134, 0)


def exercise_pair(theory, folder, stack, tag, first, value, target):
    folder.mkdir()
    text = f"""fn main() -> u8 {{
    let mut tag = {tag}u8;
    let t = &mut tag;
    let mut slot = {first}u32;
    let p = &mut slot;
    *p = {value};
    let value = *p;
    let result = *t;
    if value == {target} {{ result }} else {{ 0 }}
}}
"""
    module, table = build(folder, text, stack, name="words", functions=1)
    claim = tag_claim("Pair", module, table, stack, tag, first, value, target)
    check_frame(theory, module, stack, "Pair", claim, tag if value == target else 0)
    print(f"AnTT and WasmEdge agree on the byte and word slots, "
          f"{value:#x} vs {target:#x}, stack {stack}.")
    return module, table


def check_pair(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        args = (16, 42, 7, 0x89abcdef, 0x89abcdef)
        module, table = exercise_pair(theory, folder / "match", *args)
        # One differing bit in the top byte must change the branch.
        exercise_pair(theory, folder / "miss", 65536, 42, 7, 0x89abcdef, 0x09abcdef)
        exercise_pair(theory, folder / "maximum", 32, 255, 0, 0xffffffff, 0xffffffff)
        exercise_pair(theory, folder / "short", 0, 134, 1, 0, 0)

        # Redirect only the overwritten initializer to frame offset 8.
        # It still validates and returns 42, but the file proof must fail.
        original = module.read_bytes()
        store = bytes([0x36, 2, 4])
        if original.count(store) != 2:
            raise ValueError("expected two aligned word stores at offset 4")
        other = folder / module.name
        other.write_bytes(original.replace(store, bytes([0x36, 2, 8]), 1))
        check_modes(other, 42, trap=False)
        (theory / "Lib.antt").write_text(tag_claim("Pair", other, table, *args))
        reference.expect_failure(theory, "encoded", "certificate", "sample")
        print("AnTT rejected the changed word offset despite the same exit in every mode.")


def exercise_nested(theory, folder, stack, tag, first, value, target):
    folder.mkdir()
    text = f"""fn inner() -> u8 {{
    let mut slot = {first}u8;
    let ptr = &mut slot;
    *ptr = {value};
    *ptr
}}

fn main() -> u8 {{
    let mut tag = {tag}u8;
    let t = &mut tag;
    let value = inner();
    let result = *t;
    if value == {target} {{ result }} else {{ 0 }}
}}
"""
    module, table = build(folder, text, stack, name="nested", functions=2)
    claim = tag_claim("Nested", module, table, stack, tag, first, value, target)
    check_frame(theory, module, stack, "Nested", claim, tag if value == target else 0)
    print(f"AnTT and WasmEdge agree on the caller byte {tag} across inner() -> {value}, "
          f"target {target}, stack {stack}.")
    return module, table


def check_nested(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        args = (32, 42, 7, 99, 99)
        module, table = exercise_nested(theory, folder / "match", *args)
        other, changed = exercise_nested(theory, folder / "changed", 32, 42, 8, 99, 99)
        # Cross only the callee's MIR, retaining the original caller and item IDs.
        main, inner = table
        _, replacement = changed
        crossed = {main: table[main], inner: changed[replacement]}
        proof = theory / "Lib.antt"
        proof.write_text(tag_claim("Nested", module, crossed, *args))
        reference.expect_failure(theory, "mir_inner", "certificate", "sample")
        proof.write_text(tag_claim("Nested", other, table, *args))
        reference.expect_failure(theory, "encoded", "certificate", "sample")
        print("AnTT rejected both mismatches of the callee's overwritten initializer.")
        exercise_nested(theory, folder / "miss", 65536, 255, 7, 0, 1)
        # A real proc_exit(134) and two guard traps have the same process exit code.
        for size in (32, 16, 0):
            exercise_nested(theory, folder / f"guard-{size}", size, 134, 1, 255, 255)


def chain_source(names, callers, first, value):
    functions = [f"""fn {names[-1]}() -> u8 {{
    let mut slot = {first}u8;
    let ptr = &mut slot;
    *ptr = {value};
    *ptr
}}
"""]
    for i in reversed(range(len(callers))):
        tag, target = callers[i]
        functions.append(f"""fn {names[i]}() -> u8 {{
    let mut tag = {tag}u8;
    let t = &mut tag;
    let value = {names[i + 1]}();
    let result = *t;
    if value == {target} {{ result }} else {{ 0 }}
}}
""")
    return "\n".join(functions)


def chain_claim(module, table, names, callers, first, value, stack, expected):
    # Discovery order proposes the chain. Matches checks each decoded
    # function and call target, and the encoder checks every Wasm index.
    ids = list(table)
    chain = f"leaf {ids[-1]} ({first}, omega) ({value}, omega)"
    for i in reversed(range(len(callers))):
        tag, target = callers[i]
        label = reference.literal(f"{module.stem}::{names[i + 1]}".encode())
        chain = f"caller {ids[i]} ({tag}, omega) ({target}, omega) {label} (\n    {chain})"
    mir = "(refl, " * len(callers) + "refl" + ")" * len(callers)
    trap = stack < 16 * len(names)
    if trap:
        steps = 15 * (stack // 16) + 8
        end = "trap"
    else:
        steps = 26 + 33 * len(callers) + (23 if expected == 0 else 20)
        end = f"(Status.expected {1024 + stack} {expected})"
    text = reference.IMPORTS + """from RattleWasm.Command use initial
from RattleWasm.Execution use outcome, trap
from RattleWasm.FrameChain use
    Certificate, Chain, Matches, binary, caller, guards, image, leaf, prove, root, short
from RattleWasm.Machine use run
from RattleWasm.Module use Bytes
use RattleWasm.Status
from RattleWasmReference use same_source, source
from std.List use [], ◌∷◌
from std.Option use none, some
from std.Path use refl, subst, ◌≡◌
""" + reference.alignment(table) + f"""
abbrev file : Bytes
file = {reference.literal(module.read_bytes())}

abbrev crate : Bytes
crate = {reference.literal(module.stem.encode())}

abbrev chain : Chain
chain = {chain}

mir_chain : Matches entries chain
mir_chain = {mir}

encoded : file ≡ binary crate {1024 + stack} chain
encoded = refl

before_exit : outcome (run (image chain) {steps - 1} (initial (image chain) (root chain) {stack})) ≡ none
before_exit = refl

exact_exit : outcome (run (image chain) {steps} (initial (image chain) (root chain) {stack})) ≡ some {end}
exact_exit = refl
"""
    if trap:
        return text + f"""
guard_trap : outcome (run (image chain) (guards chain) (initial (image chain) (root chain) {stack}))
    ≡ some trap
guard_trap = short chain {stack} omega omega
"""
    return text + f"""
certificate : Certificate file crate (source entries {ids[0]} {stack}) {stack} chain
certificate =
    subst (λ src. Certificate file crate src {stack} chain) (same_source entries {ids[0]} {stack} aligned)
      (prove chain {stack} omega omega file crate entries mir_chain encoded)

sample : certificate.refines.code ≡ {expected}
sample = certificate.status
"""


def exercise_frames(theory, folder, stack, callers, first, value):
    folder.mkdir()
    names = ["main"] + [f"level{i + 1}" for i in range(len(callers))]
    text = chain_source(names, callers, first, value)
    module, table = build(folder, text, stack, name="frames", functions=len(names))
    check_ordinary(module, stack)
    expected = value
    for tag, target in reversed(callers):
        expected = tag if expected == target else 0
    trap = stack < 16 * len(names)
    proof = chain_claim(module, table, names, callers, first, value, stack, expected)
    (theory / "Lib.antt").write_text(proof)
    report = check(theory, reference.REFERENCE | {
        "WasmCertificate", "RattleWasm.FrameChain", "RattleWasm.StackCall",
        "RattleWasm.FrameMemory", "RattleWasm.NestedMir", "RattleWasm.Slot",
    }, declared=True)
    required = {"aligned", "mir_chain", "encoded", "before_exit", "exact_exit"}
    required.update({"guard_trap"} if trap else {"certificate", "sample"})
    missing = required - set(report["declared"]["WasmCertificate"])
    if missing:
        raise SystemExit(f"missing frame chain proofs: {sorted(missing)}")
    check_modes(module, 134 if trap else expected, trap=trap)
    print(f"AnTT and WasmEdge agree on {len(names)} frames, stack {stack}, "
          f"outcome {'trap' if trap else expected}.")
    return module, table, names


def check_frame_chains(theory):
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        exercise_frames(theory, folder / "minimum", 48, [(42, 43), (43, 99)], 7, 99)
        callers = [(134, 43), (43, 100), (100, 99)]
        for size in (64, 48, 32):
            exercise_frames(theory, folder / f"guard-{size}", size, callers, 7, 99)
        # A miss is an ordinary zero result. The next caller can match
        # zero and pass its own tag back through the remaining frames.
        deep = [(i, i + 1) for i in range(1, 6)] + [(6, 0), (7, 254)]
        exercise_frames(theory, folder / "deep", 128, deep, 0, 255)
        # A miss in the middle propagates zero. Its own tag is still
        # loaded and checked, even though changing it leaves the exit alone.
        miss = [(42, 43), (43, 101), (100, 99)]
        module, table, names = exercise_frames(theory, folder / "miss", 65536, miss, 7, 99)
        changed = [(42, 43), (44, 101), (100, 99)]
        other, replacement, _ = exercise_frames(theory, folder / "changed", 65536, changed, 7, 99)
        proof = theory / "Lib.antt"
        proof.write_text(chain_claim(module, replacement, names, miss, 7, 99, 65536, 0))
        reference.expect_failure(theory, "mir_chain", "certificate", "sample")
        proof.write_text(chain_claim(other, table, names, miss, 7, 99, 65536, 0))
        reference.expect_failure(theory, "encoded", "certificate", "sample")
        print("AnTT rejected both mismatches of an intermediate frame despite the same exit.")


def check_abi(theory):
    check_aggregates(theory)
    check_widths(theory)
    check_application(theory)
    check_linked_units()
    check_native_contract(theory)
    check_instances(theory)
    check_raw_places(theory)


def check_memory(theory):
    check_refusals(theory)
    check_full_page(theory)
    check_remap_growth(theory)
    check_mappings(theory)
    check_partial_release(theory)
    check_remapping(theory)
    check_statics(theory)
    check_records(theory)
    check_accesses(theory)


def check_calls(theory):
    check_recursion(theory)
    check_replays(theory)
    check_overflows(theory)
    check_cycles(theory)
    check_slot(theory)
    check_pair(theory)
    check_nested(theory)
    check_frame_chains(theory)
    check_chains(theory)
    for case in [(7, 32, 42), (0, 32, 0), (24, 65536, 0), (7, 0, 134), (7, 16, 134)]:
        with tempfile.TemporaryDirectory() as work:
            exercise(theory, Path(work), *case)
    with tempfile.TemporaryDirectory() as work:
        baseline = exercise(theory, Path(work), 2, 32, 0)
        check_options(Path(work), baseline[1])
        reject_changed_site(theory, *baseline, "x < 3", "x < 4", "inner_guard", "inner_join", "count_call")
        reject_changed_site(theory, *baseline, "wrapping_mul(3)", "wrapping_mul(4)",
                            "site_mul", "inner_join", "count_call")
        reject_changed_site(theory, *baseline, "wrapping_sub(1)", "wrapping_sub(2)", "site_sub", "count_call")
        reject_changed_site(theory, *baseline, "total = 1u32", "total = 2u32", "count_call")
        reject_changed_site(theory, *baseline, "== 246", "== 247", "linked")
        reject_changed_mir(theory, *baseline)
        reject_changed_file(theory, *baseline)
        reject_changed_meaning(theory, *baseline)


GROUPS = {"abi": check_abi, "memory": check_memory, "calls": check_calls}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=GROUPS, help="run one group (default: all)")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as project:
        theory = reference.prepare(Path(project))
        for group in [args.group] if args.group else GROUPS:
            print(f"Checking machine group {group}")
            GROUPS[group](theory)
