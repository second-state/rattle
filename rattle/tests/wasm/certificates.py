# SPDX-License-Identifier: Apache-2.0
"""Exercise the public verification path and require real kernel failures for changed bytes."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / "build/wasm/proofs"
TOTAL = "tests/prover/claims/total:total"
ROWS = "tests/prover/claims/rows:rows"


def build(mode, source, output, *options, error=None, **env):
    result = subprocess.run(["./wasm.sh", mode, source, output, *options], cwd=ROOT,
                            env={**os.environ, **env}, text=True, capture_output=True, timeout=120)
    log = result.stdout + result.stderr
    if (error is None and result.returncode) or (error and (not result.returncode or error not in log)):
        raise SystemExit(f"{mode} {source}: expected {error or 'success'}, got {result.returncode}\n{log}")


def exercise(folder):
    module = folder / "checked.wasm"
    evidence = folder / "checked.wasm.proof.json"
    edge = folder / "edge.rt"
    edge.write_text("fn main() -> u8 { 255 }\n")
    for source, code, options in [(edge, 255, ["--stack-size", "1"]),
                                  (ROWS, 0, ["--stack-size", "16"]), (TOTAL, 3, [])]:
        build("verify-mir", source, module, *options)
        build("recheck-mir", source, module, *options)
        body = module.read_bytes()
        ordinary = folder / "ordinary.wasm"
        subprocess.run(["./wasm.sh", source, ordinary, *options], cwd=ROOT, check=True, timeout=120)
        if body != ordinary.read_bytes():
            raise SystemExit("constant certificate does not cover ordinary codegen")
        report = json.loads(evidence.read_bytes())
        if (report["wasm_sha256"] != hashlib.sha256(body).hexdigest()
                or report["exit_status"] != code or report["antt"] != "accepted"
                or report["stack"] != (16 if options else 8388608)
                or report["source_contracts_checked"] or "proof : Refines" not in report["certificate"]
                or report.get("projected_contract_checked") is not True
                or f"kept : Constant.Keeps {code} {report['stack']}" not in report["certificate"]
                or not any(item["file"] == "wasi.mir" for item in report["mir"])):
            raise SystemExit(f"bad proof report for {source}")
        result = subprocess.run([os.environ.get("WASMEDGE", "wasmedge"), module],
                                capture_output=True, timeout=30)
        if result.returncode != code or result.stdout or result.stderr:
            raise SystemExit(f"unexpected WasmEdge result for {source}: {result}")
        (REPORTS / f"exit-{code}.proof.json").write_bytes(evidence.read_bytes())
        if source == edge:
            edge.write_text("fn main() -> u8 { 254 }\n")
            build("recheck-mir", source, module, *options, error="bytes ≡ binary")
            # A different requested size with identical rounded bounds still
            # has to match the saved build options.
            edge.write_text("fn main() -> u8 { 255 }\n")
            build("recheck-mir", source, module, "--stack-size", "16", error="proof report differs")

    original = evidence.read_bytes()
    # These are mutations of the real module, including a type-correct
    # replacement for the guard's unreachable and a different return value.
    for before, after in [
        (b"\x41\x03\x0f", b"\x41\x04\x0f"),
        (b"\x04\x40\x00\x0b", b"\x04\x40\x01\x0b"),
        (b"\x10\x01\x10\x02", b"\x10\x02\x10\x01"),
        (b"proc_exit", b"proc_exiT"),
    ]:
        if before not in body:
            raise SystemExit(f"missing test pattern {before!r}")
        module.write_bytes(body.replace(before, after, 1))
        build("recheck-mir", TOTAL, module, error="bytes ≡ binary")
    module.write_bytes(body + b"\x00")
    build("recheck-mir", TOTAL, module, error="bytes ≡ binary")
    module.write_bytes(body)
    evidence.write_bytes(original.replace(b"proof : Refines", b"bad : Refines"))
    build("recheck-mir", TOTAL, module, error="proof report differs")
    evidence.write_bytes(original)

    build("verify-mir", TOTAL, module, "--stack-size", "0", error="16-byte finish frame")
    build("verify-mir", TOTAL, module, error="no-antt", ANTT=str(folder / "no-antt"))
    build("verify-mir", TOTAL, module, error="MIR verification failed", ANTT="/bin/true")
    build("verify-mir", "tests/programs/hello:hello", module, error="unsupported MIR")
    if module.read_bytes() != body or evidence.read_bytes() != original:
        raise SystemExit("a failed verification changed a previously accepted artifact")
    print("MIR certificates checked for 0, 3 and 255. Changed bytes and missing evidence rejected.")


def exercise_replay(folder):
    module = folder / "replay.wasm"
    evidence = folder / "replay.wasm.proof.json"
    ordinary = folder / "ordinary.wasm"
    for source, stack, outcome, options, fields in [
        (TOTAL, [], "exited", ["--prove-total", "3", "--expect", "3", "--fuel", "40"],
         {"exit_status": 3, "fuel": 40, "linked_mir_units": ["total.mir"], "total_return": 3}),
        ("tests/wasm/replay_tree.rt", ["--stack-size", "47"], "stack_overflow", ["--overflow"],
         {"requested_stack": 47, "stack": 48, "projected_functions": 3}),
        ("tests/wasm/replay_loop.rt", ["--stack-size", "64"], "diverges", ["--check-unit", "--cycle", "26", "2"],
         {"prefix": 26, "period": 2}),
        ("tests/wasm/replay_tree.rt", ["--stack-size", "64"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "147"],
         {"exit_status": 42, "recursive_helpers": [{"index": 3, "result": 41}]}),
        ("tests/wasm/replay_tree.rt", ["--stack-size", "48"], "stack_overflow",
         ["--check-unit", "--overflow", "--summarize", "--fuel", "78"],
         {"stack": 48, "recursive_helpers": [{"index": 3, "result": 41}]}),
        ("tests/wasm/replay_branches.rt", ["--stack-size", "80"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "464"],
         {"exit_status": 42, "recursive_helpers": [{"index": 3, "result": 42, "children": 2}]}),
        ("tests/wasm/replay_recursive_store.rt", ["--stack-size", "80"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "181"],
         {"exit_status": 42, "recursive_helpers": [{"index": 3, "result": 1, "stored_byte": 41}]}),
        ("tests/wasm/replay_recursive_store.rt", ["--stack-size", "64"], "stack_overflow",
         ["--overflow", "--summarize", "--fuel", "101"],
         {"stack": 64, "recursive_helpers": [{"index": 3, "result": 1, "stored_byte": 41}]}),
        ("tests/wasm/replay_descent_store.rt", ["--stack-size", "80"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "193"],
         {"exit_status": 42, "recursive_helpers": [
             {"index": 3, "result": 1, "stored_byte": 41, "descent_byte": 7}]}),
        ("tests/wasm/replay_descent_store.rt", ["--stack-size", "64"], "stack_overflow",
         ["--overflow", "--summarize", "--fuel", "113"],
         {"stack": 64, "recursive_helpers": [
             {"index": 3, "result": 1, "stored_byte": 41, "descent_byte": 7}]}),
        ("tests/wasm/replay_indexed_store.rt", ["--stack-size", "80"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "266"],
         {"stack": 80, "recursive_helpers": [
             {"index": 3, "result": 1, "stored_byte": 41, "descent_byte": 7, "return_byte": 9}]}),
        ("tests/wasm/replay_indexed_store.rt", ["--stack-size", "48"], "stack_overflow",
         ["--overflow", "--summarize", "--fuel", "114"],
         {"stack": 48, "recursive_helpers": [
             {"index": 3, "result": 1, "stored_byte": 41, "descent_byte": 7, "return_byte": 9}]}),
        ("tests/wasm/replay_paired_store.rt", ["--stack-size", "80"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "300"],
         {"stack": 80, "recursive_helpers": [
             {"index": 3, "result": 1, "stored_byte": 41, "descent_byte": 7, "return_byte": 9}]}),
        ("tests/wasm/replay_paired_store.rt", ["--stack-size", "48"], "stack_overflow",
         ["--overflow", "--summarize", "--fuel", "145"],
         {"stack": 48, "recursive_helpers": [
             {"index": 3, "result": 1, "stored_byte": 41, "descent_byte": 7, "return_byte": 9}]}),
        ("tests/wasm/replay_split.rt", ["--stack-size", "96"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "440"],
         {"exit_status": 42, "recursive_helpers": [
             {"index": 3, "result": 42, "children": 2, "decrements": [1, 2]}]}),
        ("tests/wasm/replay_static.rt", ["--stack-size", "64512"], "exited", ["--check-unit", "--expect", "42"],
         {"exit_status": 42, "stack": 64512, "projected_statics": 3}),
        ("tests/wasm/replay_static_tree.rt", ["--stack-size", "32"], "stack_overflow", ["--overflow"],
         {"projected_statics": 1}),
        ("tests/wasm/replay_static_tree.rt", ["--stack-size", "64"], "exited",
         ["--expect", "42", "--summarize", "--fuel", "125"],
         {"projected_statics": 1, "recursive_helpers": [{"index": 3, "result": 42}]}),
        ("tests/wasm/replay_static_tree.rt", ["--stack-size", "32"], "stack_overflow",
         ["--overflow", "--summarize", "--fuel", "44"],
         {"projected_statics": 1, "recursive_helpers": [{"index": 3, "result": 42}]}),
        ("tests/wasm/replay_static_loop.rt", ["--stack-size", "32"], "diverges", ["--cycle", "9", "2"],
         {"projected_statics": 1, "prefix": 9, "period": 2}),
        ("tests/wasm/replay_pages.rt", ["--stack-size", "512"], "exited", ["--expect", "42", "--fuel", "1024"],
         {"exit_status": 42, "stack": 512, "fuel": 1024}),
        ("tests/wasm/replay_sparse.rt", ["--stack-size", "512"], "exited", ["--expect", "42", "--fuel", "922"],
         {"exit_status": 42, "stack": 512, "fuel": 922}),
        ("tests/wasm/replay_reuse.rt", ["--stack-size", "512"], "exited", ["--expect", "42", "--fuel", "2048"],
         {"exit_status": 42, "stack": 512, "fuel": 2048}),
        ("tests/wasm/replay_move.rt", ["--stack-size", "512"], "exited", ["--expect", "42", "--fuel", "2365"],
         {"exit_status": 42, "stack": 512, "fuel": 2365}),
        ("tests/wasm/replay_partial.rt", ["--stack-size", "512"], "exited", ["--expect", "42", "--fuel", "1641"],
         {"exit_status": 42, "stack": 512, "fuel": 1641}),
        ("tests/wasm/replay_capacity.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--refused-map", "4294901761", "--refused-map", "4294967296", "--fuel", "116"],
         {"exit_status": 42, "stack": 512, "fuel": 116, "refused_map_bytes": [4294901761, 4294967296],
          "memory_grow_bytes": 0, "growth_budget": "mir"}),
        ("tests/wasm/replay_growth.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--refused-map", "4294901761", "--refused-map", "4294967296",
          "--fuel", "1215", "--growth-bytes", "65536"],
         {"exit_status": 42, "stack": 512, "fuel": 1215, "refused_map_bytes": [4294901761, 4294967296],
          "memory_grow_bytes": 65536, "growth_budget": "mir"}),
        ("tests/wasm/replay_pages.rt", ["--stack-size", "512"], "exited",
         ["--check-unit", "--expect", "42", "--fuel", "964", "--growth-bytes", "65536", "--growth-budget", "wasm"],
         {"exit_status": 42, "stack": 512, "fuel": 964, "refused_map_bytes": [],
          "memory_grow_bytes": 65536, "growth_budget": "wasm"}),
        ("tests/wasm/replay_bits64.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "130"],
         {"exit_status": 42, "stack": 512, "fuel": 130, "projected_functions": 2}),
        ("tests/wasm/replay_bulk_move.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "195"],
         {"exit_status": 42, "stack": 512, "fuel": 195, "projected_functions": 4, "projected_types": 1}),
        ("tests/wasm/replay_large_nested.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "189"],
         {"exit_status": 42, "stack": 512, "fuel": 189, "projected_functions": 3, "projected_types": 1}),
        ("tests/wasm/replay_dense.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "164"],
         {"exit_status": 42, "stack": 512, "fuel": 164, "projected_functions": 5}),
        ("tests/wasm/replay_abi_three.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "102"],
         {"exit_status": 42, "stack": 512, "fuel": 102, "projected_types": 1, "projected_impls": 1}),
        ("tests/wasm/replay_dispatch.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "87"],
         {"exit_status": 42, "stack": 512, "fuel": 87, "projected_functions": 4, "projected_impls": 2}),
        ("tests/wasm/replay_generic.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "109"],
         {"exit_status": 42, "stack": 512, "fuel": 109, "projected_functions": 3}),
        ("tests/wasm/replay_static_record.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "39"],
         {"exit_status": 42, "stack": 512, "fuel": 39, "projected_statics": 1, "projected_types": 1}),
        ("tests/wasm/replay_atomic_add.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "105"],
         {"exit_status": 42, "stack": 512, "fuel": 105, "projected_statics": 1, "projected_types": 3,
          "projected_functions": 3}),
        ("tests/wasm/replay_static_calls.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "58"],
         {"exit_status": 42, "stack": 512, "fuel": 58, "projected_statics": 2, "projected_functions": 3}),
        ("tests/wasm/replay_static_chain.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "31"],
         {"exit_status": 42, "stack": 512, "fuel": 31, "projected_statics": 3}),
        ("tests/wasm/replay_static_buffer.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "34"],
         {"exit_status": 42, "stack": 512, "fuel": 34, "projected_statics": 2, "projected_types": 2}),
        ("tests/wasm/replay_static_stack.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "167"],
         {"exit_status": 42, "stack": 512, "fuel": 167, "projected_statics": 2, "projected_types": 3,
          "projected_functions": 6}),
        ("tests/wasm/replay_repeated.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "34"],
         {"exit_status": 42, "stack": 512, "fuel": 34, "projected_statics": 2, "projected_types": 1}),
        ("tests/wasm/replay_nested.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "81"],
         {"exit_status": 42, "stack": 512, "fuel": 81, "projected_types": 2}),
        ("tests/wasm/replay_empty_vec.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "237"],
         {"exit_status": 42, "stack": 512, "fuel": 237, "projected_statics": 11, "projected_types": 24,
          "projected_functions": 145, "projected_impls": 2, "projected_thread_locals": 1}),
        ("tests/wasm/replay_box.rt", ["--stack-size", "8192"], "exited",
         ["--expect", "42", "--fuel", "22200"],
         {"exit_status": 42, "stack": 8192, "fuel": 22200, "projected_statics": 13, "projected_types": 31,
          "projected_functions": 267, "projected_impls": 3, "projected_thread_locals": 3}),
        ("tests/wasm/replay_vec.rt", ["--stack-size", "8192"], "exited",
         ["--expect", "42", "--fuel", "23939"],
         {"exit_status": 42, "stack": 8192, "fuel": 23939, "projected_statics": 14, "projected_types": 33,
          "projected_functions": 299, "projected_impls": 3, "projected_thread_locals": 3}),
        ("tests/wasm/replay_saturating.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "377"],
         {"exit_status": 42, "stack": 512, "fuel": 377, "projected_functions": 3}),
        ("tests/wasm/replay_tls.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "30"],
         {"exit_status": 42, "stack": 512, "fuel": 30, "projected_thread_locals": 1}),
        ("tests/wasm/replay_tls_pair.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "72"],
         {"exit_status": 42, "stack": 512, "fuel": 72, "projected_thread_locals": 2,
          "projected_functions": 2, "projected_types": 1, "projected_statics": 1}),
        ("tests/wasm/replay_function.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "118"],
         {"exit_status": 42, "stack": 512, "fuel": 118, "projected_functions": 4}),
        ("tests/wasm/replay_indirect.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "107"],
         {"exit_status": 42, "stack": 512, "fuel": 107, "projected_functions": 4}),
        ("tests/wasm/replay_indirect_mem.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "123"],
         {"exit_status": 42, "stack": 512, "fuel": 123, "projected_functions": 4}),
        ("tests/wasm/replay_indirect_empty.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "61"],
         {"exit_status": 42, "stack": 512, "fuel": 61, "projected_functions": 4}),
        ("tests/wasm/replay_cold_function.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "50"],
         {"exit_status": 42, "stack": 512, "fuel": 50, "projected_functions": 4,
          "projected_statics": 1}),
        ("tests/wasm/replay_tls_array.rt", ["--stack-size", "512"], "exited",
         ["--expect", "42", "--fuel", "83"],
         {"exit_status": 42, "stack": 512, "fuel": 83, "projected_thread_locals": 1,
          "projected_functions": 2, "projected_types": 4, "projected_statics": 2}),
        ("tests/wasm/replay_copy.rt", [], "exited", ["--expect", "42"],
         {"exit_status": 42, "stack": 8388608, "fuel": 512}),
    ]:
        build("verify-mir", source, module, *stack, *options)
        build("recheck-mir", source, module, *options, *stack)
        subprocess.run(["./wasm.sh", source, ordinary, *stack], cwd=ROOT, check=True, timeout=120)
        body = module.read_bytes()
        if body != ordinary.read_bytes():
            raise SystemExit(f"execution proof changed ordinary codegen for {source}")
        original = evidence.read_bytes()
        report = json.loads(original)
        has_items = bool({"projected_statics", "projected_types", "projected_impls",
                          "projected_thread_locals"} & fields.keys())
        theorem = "Loaded.Verified" if has_items else "Verified"
        if "refused_map_bytes" in fields:
            theorem = "Loaded.Refusals"
            basis = "PageBudget.host_pages" if fields["growth_budget"] == "wasm" else "PageBudget.exact"
            if f"Refusal.Execution {basis} " not in report["certificate"]:
                raise SystemExit(f"missing growth budget theorem for {source}")
        if fields.get("growth_budget") == "wasm":
            build("recheck-mir", source, module, *stack, *options[:-2],
                  error="NoProofFound: in `audited`")
            build("verify-mir", source, module, *stack, "--expect", "42", "--growth-budget", "wasm",
                  error="--growth-budget requires --growth-bytes")
        if source == "tests/wasm/replay_growth.rt":
            build("recheck-mir", source, module, *stack, *options[:-2], "--growth-bytes", "4096",
                  error="nonnegative multiple of 65536")
            build("recheck-mir", source, module, *stack, *options[:-2],
                  error="TypeMismatch: in `measured`")
        if source == "tests/wasm/replay_capacity.rt":
            build("recheck-mir", source, module, *stack, "--expect", "42", "--refused-map", "4294901760",
                  error="above the runtime limit")
            build("recheck-mir", source, module, *stack, "--expect", "42", "--refused-map", "4294901761",
                  error="TypeMismatch: in `measured`")
        extension = f"Metered {basis}" if "growth_budget" in fields else "Linkable"
        total = "--prove-total" in options
        if (report.get("application_contract_checked", False) is not total
                or report.get("conditional_linux_contract_transfer_checked", False) is not total
                or report.get("linux_mir_contract_checked", False) is not total
                or report.get("linux_mir_execution_checked", False) is not total
                or ("linux_observation : (input : Inputs)" in report["certificate"]) != total
                or ("linux_inherits {κ μ} : Native.LinuxInherits " in report["certificate"]) != total
                or ("linux_kept : (input : Inputs)" in report["certificate"]) != total
                or ("verified : Native.Verified " in report["certificate"]) != total
                or ("kept : Contract.Every " in report["certificate"]) != total):
            raise SystemExit(f"bad native contract check for {source}")
        linked = "--link-units" in options or total
        if (("linked_mir_units" in report) != linked or ("linked_declarations" in report) != linked
                or ("native_inherits {κ μ} : Native.Inherits " in report["certificate"]) != linked
                or ("native_observation : " in report["certificate"]) != linked):
            raise SystemExit(f"bad native link check for {source}")
        unit = "--check-unit" in options or linked
        if (report.get("application_functions_checked", False) is not unit
                or ("matches : Application.Checked " in report["certificate"]) != unit
                or ("application_observation : " in report["certificate"]) != unit):
            raise SystemExit(f"bad application function check for {source}")
        if (report["scope"] != "execution-replay-v1" or report["outcome"] != outcome
                or not report["mir_execution_checked"] or report["source_contracts_checked"]
                or report.get("function_extensions_checked") is not True
                or report.get("conditional_contract_transfer_checked") is not True
                or "inherits {κ μ} : Contract.Inherits " not in report["certificate"]
                or ("--summarize" in options and "SummaryRun.agrees " not in report["certificate"])
                or f"linkable : Extension.{extension} " not in report["certificate"]
                or report["wasm_sha256"] != hashlib.sha256(body).hexdigest()
                or report["antt"] != "accepted" or f"sample : {theorem}" not in report["certificate"]
                or ("exit_status" in report) != (outcome == "exited")
                or any(report[k] != v for k, v in fields.items())):
            raise SystemExit(f"bad execution proof report for {source}")
        if source == "tests/wasm/replay_static.rt":
            data = bytes.fromhex("78 56 34 12 01 02 00 28")
            if body.count(data) != 1:
                raise SystemExit("missing static data segment")
            module.write_bytes(body.replace(data, data[:4] + b"\x09" + data[5:]))
            build("recheck-mir", source, module, *stack, *options, error="TypeMismatch: in `encoded`")
            module.write_bytes(body)
            build("verify-mir", source, module, *stack, *options, "--summarize",
                  error="no candidate")

    # Keep the larger copied-array module in place for failed rechecks and builds.
    module.write_bytes(body[:-1] + bytes([body[-1] ^ 1]))
    build("recheck-mir", source, module, *options, error="TypeMismatch: in `encoded`")
    module.write_bytes(body)
    evidence.write_bytes(original.replace(b"sample : Verified", b"sample : Forged"))
    build("recheck-mir", source, module, *options, error="proof report differs")
    evidence.write_bytes(original)
    build("recheck-mir", source, module, *options, "--fuel", "511", error="proof report differs")
    build("verify-mir", source, module, "--expect", "41", error="in `checked`")
    build("verify-mir", source, module, *options, "--fuel", "1", error="in `observed`")
    build("verify-mir", source, module, "--cycle", "1", "0", error="PERIOD > 0")
    build("verify-mir", source, module, "--summarize", "--cycle", "1", "2",
          error="--summarize requires --expect")
    build("verify-mir", source, module, *options, "--summarize", error="no candidate")
    build("verify-mir", source, module, "--expect", "256", error="must be a byte")
    build("verify-mir", source, module, "--expect", "42", "--prove-total", "256", error="must be a byte")
    build("verify-mir", source, module, "--cycle", "0", "1", "--prove-total", "0",
          error="incompatible with divergence")
    build("verify-mir", source, module, *options, "--overflow", error="not allowed with argument")
    build("verify-mir", source, module, *options, error="no-antt", ANTT=str(folder / "no-antt"))
    if module.read_bytes() != body or evidence.read_bytes() != original:
        raise SystemExit("a failed replay changed previously accepted artifacts")
    print("Execution reports rechecked for exit, overflow and divergence. Changed claims rejected.")


if __name__ == "__main__":
    REPORTS.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as work:
        exercise(Path(work))
        exercise_replay(Path(work))
