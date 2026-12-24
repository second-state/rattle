# SPDX-License-Identifier: Apache-2.0
"""Check all refinement proofs and verify that a false claim is rejected."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "compiler/cli/wasm"))
from checker import (ANTT, HELLO, REFINEMENT, ROOT, THEORY, WHOLE, WRITE, check, check_contract,
                     ensure_table, project, write_project)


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


def reject_change(theory, module, before, after, lemma):
    with tempfile.TemporaryDirectory() as work:
        inputs = (THEORY / theory / "src/Input.antt").read_text()
        source = write_project(Path(work), inputs, "", whole=theory == "whole")
        wasm = source / f"{module}.antt"
        wasm.write_text(wasm.read_text().replace(before, after))
        result = subprocess.run([ANTT, "check", "--no-cache", source], capture_output=True, text=True)
        log = result.stdout + result.stderr
        if result.returncode != 1 or f"TypeMismatch: in `{lemma}`" not in log:
            sys.exit(f"expected a failed proof of {lemma}\n{log}")
        print(f"AnTT rejected the changed {theory} model at {lemma}.")


def main():
    report = check(THEORY / "src", REFINEMENT, ROOT / "build/wasm/proofs/refinement.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations without holes or axioms.")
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
