# SPDX-License-Identifier: Apache-2.0
"""Check all refinement proofs and verify that a false claim is rejected."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "compiler/cli/wasm"))
from checker import (ANTT, HELLO, REFINEMENT, ROOT, SCALAR, THEORY, WHOLE, WRITE, check, check_contract,
                     ensure_table, project, rebased, write_project)
import reference


def check_reference():
    # A packed unit function with no arguments, locals or statements.
    # This runs in the proof job before the Rattle compiler is available.
    valid = bytes([7]) + bytes(10)
    imports = reference.IMPORTS + """from RattleWasm.Packed use decode
from RattleWasmReference use reference
from std.List use [], ◌∷◌
from std.Option use IsSome, none
from std.Path use refl, ◌≡◌
"""
    with tempfile.TemporaryDirectory() as work:
        # Exercise the native link imports on a clean runner, before a compiler
        # bootstrap or an unrelated test can populate build/x86-model.
        theory = reference.prepare(Path(work), linked=True)
        proof = theory / "Lib.antt"
        proof.write_text("use RattleWasmReference.Native\n" + imports + reference.alignment({1: valid, 2: valid}))
        linked = {"WasmCertificate", "RattleWasmReference.Native", "Rattle-codegen-specs.Program",
                  "Rattle-link-specs.Loading", "X86.Base.Bits", "X86User.Abi.Elf"}
        report = check(theory, reference.REFERENCE | linked,
                       ROOT / "build/wasm/proofs/reference.json", declared=True)
        if "aligned" not in report["declared"]["WasmCertificate"]:
            sys.exit("missing packed MIR correspondence check")
        print("AnTT checked scalar decoding against the compiler's packed MIR semantics.")
        # A load from a place with one Element projection. The scalar decoder
        # accepts this dynamic-index shape together with the compiler.
        load = bytes([0, 0, 13, 0, 0, 0, 2, 3, 0, 0, 0, 1, 0, 0])
        item = valid[4:-1] + bytes([2]) + len(load).to_bytes(4, "little") + load
        projected = len(item).to_bytes(4, "little") + item
        # Both decoders reject malformed payloads. A u128 result is valid
        # for the compiler but outside the supported scalar widths.
        wide = bytes([8]) + valid[1:7] + bytes([6, 4]) + valid[8:]
        for change, bad, accepted in [("truncated payload", valid[:-1], False),
                                      ("trailing byte", valid + b"\0", False),
                                      ("u128 result", wide, True)]:
            data = reference.literal(bad)
            result = f"IsSome (reference {data})" if accepted else f"reference {data} ≡ none"
            proof.write_text(imports + f"""
scalar_rejects : decode {data} ≡ none
scalar_rejects = refl

compiler_result : {result}
{reference.UNFOLDING}
compiler_result = {"tt" if accepted else "refl"}
""" + reference.alignment({1: valid, 2: bad}))
            reference.expect_failure(theory, "aligned")
            print(f"AnTT rejected the {change} in the second row.")

        generic = valid[:4] + b"\1" + valid[5:]
        data = reference.literal(projected)
        proof.write_text(imports + f"""
scalar_accepts : IsSome (decode {data})
scalar_accepts = tt

compiler_result : IsSome (reference {data})
{reference.UNFOLDING}
compiler_result = tt
""" + reference.alignment({1: valid, 2: projected, 3: generic}))
        report = check(theory, reference.REFERENCE | {"WasmCertificate"}, declared=True)
        if "aligned" not in report["declared"]["WasmCertificate"]:
            sys.exit("missing element projection and generic function correspondence")
        print("AnTT accepted the element projection and generic declaration in packed MIR.")


def check_write():
    ensure_table()
    report = check(THEORY / "write/src", WRITE, ROOT / "build/wasm/proofs/write.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations for single-buffer writes.")
    report = check(THEORY / "hello/src", HELLO, ROOT / "build/wasm/proofs/hello.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations for Hello World.")
    check_contract()
    report = check(THEORY / "whole/src", WHOLE, ROOT / "build/wasm/proofs/whole.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations for write_all.")
    # Change the encoding and the instruction model together. Byte equality
    # alone would still hold, but the behavioral proof must fail.
    reject_change("hello", "Wasm", "little count", "little (count - 1)", "progress")
    reject_change("whole", "Module", "word 27, eq, retry", "word 27, eq, fail", "interrupted")


def reject_change(theory, module, before, after, lemma, *, diagnostic="TypeMismatch"):
    with tempfile.TemporaryDirectory() as work:
        if theory == "machine":
            (Path(work) / "antt-project.json").write_text(json.dumps(rebased(THEORY)))
            source = shutil.copytree(THEORY / "src", Path(work) / "src")
        else:
            inputs = (THEORY / theory / "src/Input.antt").read_text()
            source = write_project(Path(work), inputs, "", whole=theory == "whole")
        wasm = source / f"{module}.antt"
        body = wasm.read_text()
        if body.count(before) != 1:
            sys.exit(f"ambiguous mutation in {module}: {before}")
        wasm.write_text(body.replace(before, after))
        result = subprocess.run([ANTT, "check", "--no-cache", source], capture_output=True, text=True)
        log = result.stdout + result.stderr
        matched = any(f"{diagnostic}:" in line and
                      (f"{diagnostic}: in `{lemma}`" in line or line.endswith(f"(in `{lemma}`)"))
                      for line in log.splitlines())
        if result.returncode != 1 or not matched:
            sys.exit(f"expected a failed proof of {lemma}\n{log}")
        print(f"AnTT rejected the changed {theory} model at {lemma}.")


def main():
    required = REFINEMENT | SCALAR | {"RattleWasm.Checks", "RattleWasm.ByteAccess", "RattleWasm.Word",
                                      "RattleWasm.Slot", "RattleWasm.SlotMir", "RattleWasm.StackFrame",
                                      "RattleWasm.Pair", "RattleWasm.PairMir",
                                      "RattleWasm.Nested", "RattleWasm.NestedMir",
                                      "RattleWasm.FrameChain", "RattleWasm.FrameMemory", "RattleWasm.PointerOffset",
                                      "RattleWasm.StackCall", "RattleWasm.WideWord", "RattleWasm.Wide",
                                      "RattleWasm.DynamicMir", "RattleWasm.Data", "RattleWasm.Statics",
                                      "RattleWasm.Tile", "RattleWasm.StaticArray",
                                      "RattleWasm.Growth", "RattleWasm.GrowthCheck", "RattleWasm.ReplayMir", "RattleWasm.Atomics",
                                      "RattleWasm.Instances", "RattleWasm.Abi", "RattleWasm.ReplayEvent",
                                      "RattleWasm.Fragment", "RattleWasm.Preview", "RattleWasm.Snapshot",
                                      "RattleWasm.Compute", "RattleWasm.Replay", "RattleWasm.Trap",
                                      "RattleWasm.Placement", "RattleWasm.Serial", "RattleWasm.Divergence",
                                      "RattleWasm.Recursion", "RattleWasm.Descend",
                                      "RattleWasm.StoreCall", "RattleWasm.StorePath", "RattleWasm.ArrayIndex",
                                      "RattleWasm.Borrows", "RattleWasm.IndexedCode", "RattleWasm.IndexedStore",
                                      "RattleWasm.StorePrefix", "RattleWasm.RecursiveStore", "RattleWasm.SummaryStore",
                                      "RattleWasm.Summary", "RattleWasm.SummaryRun",
                                      "RattleWasm.SummaryCall", "RattleWasm.SummaryGuard",
                                      "RattleWasm.Cycle", "RattleWasm.Observation", "RattleWasm.Refusal",
                                      "RattleWasm.Timeline", "RattleWasm.ReplayRange", "RattleWasm.Protected",
                                      "RattleWasm.Dirty", "RattleWasm.Delta", "RattleWasm.Incremental",
                                      "RattleWasm.PageBudget", "RattleWasm.Product", "RattleWasm.Link",
                                      "RattleWasm.Extension", "RattleWasm.ExtensionCheck", "RattleWasm.Transport",
                                      "RattleWasm.Contract", "RattleWasm.Silence", "RattleWasm.Constant",
                                      "RattleWasm.Pure", "RattleWasm.PureRun", "RattleWasm.PureLoader",
                                      "RattleWasm.PureTrace",
                                      "RattleWasm.StaticStart", "RattleWasm.InputArray", "RattleWasm.InputImage",
                                      "RattleWasm.InputLoad", "RattleWasm.InputPlace", "RattleWasm.PureLinux",
                                      "RattleGuarantees.Guarantee", "RattleGuarantees.Verified"}
    report = check(THEORY / "src", required, ROOT / "build/wasm/proofs/refinement.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations without holes or axioms.")
    check_reference()
    reject_change("machine", "Pure", "(status ≡ n) ×", "(status ≡ suc n) ×", "verified_empty")
    reject_change("machine", "InputPlace", "input_bytes_id) 4096", "input_bytes_id) 0",
                  "pass", diagnostic="RewriteNoOccurrence")
    reject_change("machine", "PureTrace", "clock = why.clock", "clock = λ _. 0", "lift")
    reject_change("machine", "PureLinux", "status ≡ n", "status ≡ 0", "kept")
    reject_change("machine", "InputImage", "point input_pointers_id 0 input_bytes_id 0",
                  "point input_pointers_id 0 input_bytes_id 1", "raw")
    reject_change("machine", "PureLoader", "(linked crates) main n",
                  "(linked crates) main 0", "inherits")
    reject_change("machine", "Constant", "functions = [ (0, entry n) ]",
                  "functions = [ (1, entry n) ]", "included")
    reject_change("machine", "ExtensionCheck", "zero ↦ no_foreign_code 0",
                  "zero ↦ foreign.foreign 0", "kept")
    reject_change("machine", "ExtensionCheck", "functions = (complete 42 0).program.functions",
                  "functions = (complete 42 0).program.functions; system_calls = λ _. none", "kept")
    reject_change("machine", "Machine", "(a + b) % 4294967296", "(a * b) % 4294967296", "addition")
    reject_change("machine", "Machine", "(a + b) % 18446744073709551616",
                  "(a * b) % 18446744073709551616", "dynamic_execution")
    reject_change("machine", "Module", "negative 9 (18446744073709551615 - n)",
                  "negative 8 (18446744073709551615 - n)", "wide_signed_encoding")
    reject_change("machine", "Data", "put mem base b", "put mem (suc base) b", "contents")
    reject_change("machine", "Data", "leb top segment.0", "true", "stack_overlap")
    reject_change("machine", "Memory", "(mem.contents q) 0)", "(mem.contents q) 1)", "fresh")
    reject_change("machine", "Machine", "push (4294967295 ∷ xs)", "push (0 ∷ xs)", "refuse_step")
    reject_change("machine", "Machine", "fits store.memory addr count",
                  "fits store.memory addr 1", "fill_crosses_end")
    reject_change("machine", "Machine", "fits store.memory src count",
                  "fits store.memory src 1", "copy_source_oob")
    reject_change("machine", "Machine", "fits store.memory dst count",
                  "fits store.memory dst 1", "copy_destination_oob")
    reject_change("machine", "Replay", "cond (released b.holes q) true",
                  "cond (released b.holes q) false", "inside_hole")
    reject_change("machine", "GrowthCheck", "put overwritten 12288 37",
                  "put overwritten 12287 37", "after_hole")
    reject_change("machine", "Machine", "x ∷ take n xs", "x ∷ take 0 xs", "two_results")
    reject_change("machine", "Machine", "right left ∷ xs", "left right ∷ xs", "select_zero")
    reject_change("machine", "Product", "local_get 2, local_get 4, select",
                  "local_get 3, local_get 4, select", "saturating_product")
    reject_change("machine", "Machine", "none ↦ fallback", "none ↦ 0", "table_miss")
    reject_change("machine", "Machine", "rem_u64 (b ∷ a ∷ xs) = cond (eqb b 0)",
                  "rem_u64 (b ∷ a ∷ xs) = cond (eqb b 1)", "remainder_zero")
    reject_change("machine", "Machine", "a / (2 ^ (b % 32))", "a / (2 ^ b)", "right32")
    reject_change("machine", "Machine", "rotated_right 64 a (64 - b % 64)",
                  "rotated_right 64 a b", "rotate_high")
    reject_change("machine", "Machine", "push (leading 32 a", "push (trailing 32 a", "leading32")
    reject_change("machine", "Abi", "eqb (octet x i) 0", "true", "outside")
    reject_change("machine", "Abi", "leb (a + n) b.addresses.start", "leb a b.addresses.start",
                  "separate", diagnostic="NoProofFound")
    reject_change("machine", "Machine", "read 16 word128", "read 8 word128",
                  "vector_read_oob", diagnostic="RewriteNoOccurrence")
    reject_change("machine", "Machine", "write 16 put_word128", "write 8 put_word128",
                  "vector_write_oob", diagnostic="RewriteNoOccurrence")
    reject_change("machine", "ReplayEvent", "classify memory_grow = barrier",
                  "classify memory_grow = silent", "growth_barrier")
    reject_change("machine", "ReplayEvent", "classify memory_copy = barrier",
                  "classify memory_copy = silent", "copy_barrier")
    reject_change("machine", "ReplayEvent", "classify (call_indirect _) = barrier",
                  "classify (call_indirect _) = silent", "indirect_barrier")
    reject_change("machine", "Machine", "invoke store (record f { stack = xs }) callers",
                  "invoke store f callers", "via_table")
    reject_change("machine", "ReplayEvent", "store64_with _ n) = writing 8",
                  "store64_with _ n) = writing 4", "array_replay", diagnostic="NoProofFound")
    reject_change("machine", "ReplayEvent", "load8 n) = reading 1 n",
                  "load8 n) = writing 1 n", "array_replay", diagnostic="NoProofFound")
    reject_change("machine", "Preview", "select b (body left m) (body right m)",
                  "select b (body right m) (body left m)", "statement")
    reject_change("machine", "Compute", "r.0, b ∷ r.1", "r.0, true ∷ r.1",
                  "record_check", diagnostic="NoProofFound")
    reject_change("machine", "Dirty", "ranges (write r _ _ _) rs = r ∷ rs",
                  "ranges (write r _ _ _) rs = rs", "preserve", diagnostic="NoProofFound")
    reject_change("machine", "Delta", "cond (eqb id i) (r ∷ rs) rs",
                  "cond (eqb id i) (range r.start (r.size - 1) ∷ rs) rs", "outside", diagnostic="NoProofFound")
    reject_change("machine", "Placement", "floor code 16 (active st f back)",
                  "floor code 0 (active st f back)", "inferred", diagnostic="NoProofFound")
    reject_change("machine", "Trap", "run code 7 (active st f back)",
                  "run code 6 (active st f back)", "forced")
    reject_change("machine", "Serial", "pop (_, a, cons t more) = ((_, a, more), t)",
                  "pop (_, a, cons t more) = (begin a, t)", "pop")
    reject_change("machine", "Descend", "before = λ _. 21", "before = λ _. 20", "rule")
    reject_change("machine", "Descend", "until (spec kind) n ticks k ≡ 21 * k + ticks",
                  "until (spec kind) n ticks k ≡ 21 * k + 7", "prefix_cost", diagnostic="TacticRefused")
    reject_change("machine", "Descend", "31 + 2 * tree n", "31 + tree n", "cost",
                  diagnostic="TacticRefused")
    reject_change("machine", "Descend", "40 + b + a", "40 + b + b", "cost", diagnostic="TacticRefused")
    reject_change("machine", "StorePrefix", "memory = λ _ mem. put mem pointer.address tag",
                  "memory = λ _ mem. mem", "base")
    reject_change("machine", "StorePrefix", "world = λ _. next", "world = λ _ w. w", "walked")
    reject_change("machine", "StorePrefix", "stored (suc _) mem = put mem pointer.address tag",
                  "stored (suc _) mem = mem", "written")
    reject_change("machine", "Borrows", "some ((a, rest.0), tail)", "some ((0, rest.0), tail)", "pop_push")
    reject_change("machine", "Borrows", "guard (eqb v a)", "guard true", "strip", diagnostic="NoProofFound")
    reject_change("machine", "StoreCall", "model.before * k + 8", "model.before * k + 7", "prove")
    reject_change("machine", "SummaryStore", "&& model.safe p x (n - frames) frames c.world c.memory",
                  "&& true", "blocked", diagnostic="NoProofFound")
    reject_change("machine", "SummaryStore", "delay = ABI.delay model n", "delay = ABI.delay model n + 1",
                  "applied")
    reject_change("machine", "SummaryStore",
                  "&& sync (returned x c after).0 (model.memory (bases model.extra x) n c.memory)",
                  "&& true", "applied", diagnostic="NoProofFound")
    reject_change("machine", "StorePath", "partial n k (update base (path.enter (suc (n + k))) mem)",
                  "partial n k mem", "prefix")
    reject_change("machine", "StorePath", "update base (path.leave (suc n)) (memory n",
                  "update base (path.enter (suc n)) (memory n", "rule")
    reject_change("machine", "IndexedCode", "before = 35", "before = 34", "steps")
    reject_change("machine", "IndexedCode", "after = 20", "after = 19", "steps")
    reject_change("machine", "IndexedCode", "suc _ ↦ right m", "suc _ ↦ left m", "steps")
    reject_change("machine", "IndexedCode", "allowed = λ n. ltb n shape.count",
                  "allowed = λ n. leb n shape.count", "base", diagnostic="TacticRefused")
    reject_change("machine", "Summary", "n + (suc rule.delay + ticks rest)",
                  "n + (rule.delay + ticks rest)", "follow")
    reject_change("machine", "SummaryRun", "live (k v) ks after, s", "live (k v) ks w, s", "resume")
    reject_change("machine", "SummaryRun", "finish (finished s t && exhausted bs) m",
                  "finish (exhausted bs) m", "walk")
    reject_change("machine", "SummaryCall", "leb (c.bottom + 16 * (n + 1)) c.top",
                  "leb (c.bottom + 16 * n) c.top", "sound", diagnostic="TacticRefused")
    reject_change("machine", "SummaryCall", "&& leb frames n", "&& true",
                  "blocked", diagnostic="NoProofFound")
    reject_change("machine", "SummaryCall", "ticks = 21 * frames + 1",
                  "ticks = 21 * frames + 2", "barrier")
    reject_change("machine", "Observation", "cond refused overflowed crashed",
                  "overflowed", "unmarked_trap")
    reject_change("machine", "Observation", "clock (suc n) = why.clock n",
                  "clock (suc n) = 0", "explains")
    reject_change("machine", "Refusal", "ltb 4294901760 size",
                  "leb 4294901760 size", "within_capacity")
    reject_change("machine", "Refusal", "m.charged + delta * 65536",
                  "m.charged + delta * 4096", "host_growth")
    reject_change("machine", "Refusal", "finish resize_call _ (zero ∷ _) m = record m { pending = none }",
                  "finish resize_call n (zero ∷ _) m = record m { pending = none; sizes = [ n ] }",
                  "resize_failure")
    reject_change("machine", "Timeline", "clock = λ n. suc (it.clock n)",
                  "clock = λ n. it.clock n", "push")
    reject_change("machine", "PageBudget", "n / 65536 * 65536 + 4096",
                  "n / 65536 * 65536", "first")
    reject_change("machine", "WideWord",
                  "wide_zero_effect = wide_word_effect (empty 1) 0 42",
                  "wide_zero_effect = wide_word_effect (empty 1) 0 43", "wide_zero_effect")
    reject_change("machine", "Machine", "dispatch lt_u (b ∷ a ∷ xs)",
                  "dispatch lt_u (a ∷ b ∷ xs)", "less")
    reject_change("machine", "Machine", "write 1 put (a + offset) x xs",
                  "write 1 put (a + offset) (x + 1) xs", "write_step")
    reject_change("machine", "Machine", "read 1 byte (a + offset) xs",
                  "read 1 (λ mem q. byte mem q + 1) (a + offset) xs", "read_step")
    reject_change("machine", "Machine", "write 2 put_half (a + offset) x xs",
                  "write 1 put_half (a + offset) x xs", "half_cross_page")
    reject_change("machine", "Machine", "read 2 half (a + offset) xs",
                  "read 2 half (a + offset + 1) xs", "half_access")
    reject_change("machine", "Machine", "write 4 put_word (a + offset) x xs",
                  "write 4 put_word (a + offset) (x + 1) xs", "write_step")
    reject_change("machine", "Machine", "read 4 word (a + offset) xs",
                  "read 4 (λ mem q. word mem q % 256) (a + offset) xs", "read_step")
    reject_change("machine", "Module", "exponent align2 = 1", "exponent align2 = 2",
                  "alignment_hints")
    reject_change("machine", "Checks", "payload = from_list [ byte 7",
                  "payload = from_list [ byte 8", "byte_path")
    reject_change("machine", "Checks", "word_bytes = number_bytes little_endian 4 sample_word",
                  "word_bytes = number_bytes little_endian 4 0x88ab_cdef", "word_path")
    reject_change("machine", "SlotMir", "store x (constant t a)", "store x (constant t b)",
                  "writes", diagnostic="NoProofFound")
    reject_change("machine", "Slot", "prepend_access init 2", "prepend_access init 1",
                  "accesses", diagnostic="RewriteNoOccurrence")
    reject_change("machine", "PairMir", "store p (constant word t.value)",
                  "store p (constant word t.first)", "requests")
    reject_change("machine", "Pair", "after.image 0 marked_block", "after.image 1 marked_block",
                  "read_both")
    reject_change("machine", "Pair", "const n ∷ store32 4", "const n ∷ store32 8", "prepare")
    reject_change("machine", "StackCall", "prior_image.image at b", "prior_image.image 0 b",
                  "reload_tag")
    reject_change("machine", "FrameMemory", "let dead = record b { live = false }",
                  "let dead = record b { live = true }", "pop")
    reject_change("machine", "FrameChain", "15 + cost child + 18", "15 + cost child + 17",
                  "refine")
    reject_change("machine", "FrameChain", "16 + space child", "8 + space child", "refine")
    reject_change("machine", "PointerOffset", "range (pointer.address + offset) width",
                  "range (pointer.address + offset + 1) width", "offset_pointer_image",
                  diagnostic="NoProofFound")
    reject_change("machine", "NestedMir", "call 3 (function id [])", "call 3 (function 0 [])",
                  "requests")
    reject_change("machine", "Invariant", "MemoryStateImage world.memory store.memory",
                  "MemoryStateImage world.memory (record store.memory { pages = 65537 })", "prove")
    reject_change("machine", "Machine", "{ locals = set f.locals i x }", "{ locals = f.locals }",
                  "store_local")
    reject_change("machine", "Call", "run image 6", "run image 5", "refine")
    reject_change("machine", "Machine", "jump store f callers 0", "jump store f callers 1", "close")
    reject_change("machine", "Loop", "stop ≡ br 2", "stop ≡ br 1", "control")
    reject_change("machine", "CountCall", "cost n = 34 * n + 29", "cost n = 34 * n + 28",
                  "refine", diagnostic="RewriteNoOccurrence")
    reject_change("machine", "Entry", "(arm t.hit) (arm t.miss)", "(arm t.miss) (arm t.hit)",
                  "decide", diagnostic="NoProofFound")
    reject_change("machine", "Entry", "(exit t.hit) skip", "(exit t.miss) skip",
                  "decide", diagnostic="NoProofFound")
    reject_change("machine", "Status", "run image 23", "run image 22", "close")
    reject_change("machine", "Stages", "const rhs ∷ call", "const 0 ∷ call", "two",
                  diagnostic="RewriteNoOccurrence")
    reject_change("machine", "Stages", "steps (binary _ _) _ = 7", "steps (binary _ _) _ = 6", "two")
    reject_change("machine", "Status", "remaining joined = 11", "remaining joined = 10", "result")
    reject_change("machine", "Stages", "suc (steps s.kind ns.0)", "steps s.kind ns.0", "follow",
                  diagnostic="RewriteNoOccurrence")
    reject_change("machine", "Command", "36 + release", "35 + release", "prove", diagnostic="TacticRefused")
    reject_change("machine", "Simulation", "m ≡ last 0", "m ≡ last 1", "completed")
    check_write()
    with tempfile.TemporaryDirectory() as work:
        source = project(Path(work), """from RattleWasm use finish, proc_exit
from std.Path use refl, ◌≡◌

example : finish 1040 1024 3 ≡ proc_exit 3
example = refl
""")
        check(source, REFINEMENT | {"WasmCertificate"})
        file = source / "Lib.antt"
        file.write_text(file.read_text().replace("proc_exit 3", "proc_exit 4"))
        rejected = subprocess.run([ANTT, "report", "--no-cache", source], stdout=subprocess.PIPE)
        refusal = json.loads(rejected.stdout)
        if rejected.returncode != 1 or refusal["verdict"] != "rejected:user":
            sys.exit("AnTT did not reject the changed exit status")
        print("AnTT rejected the changed exit status.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
