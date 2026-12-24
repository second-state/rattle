# SPDX-License-Identifier: Apache-2.0
"""Check all refinement proofs and verify that a false claim is rejected."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "compiler/cli/wasm"))
from checker import (ANTT, HELLO, REFINEMENT, ROOT, THEORY, WRITE, check, ensure_table,
                     hello_project, project)


def check_write():
    ensure_table()
    report = check(THEORY / "write/src", WRITE, ROOT / "build/wasm/proofs/write.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations for single-buffer writes.")
    report = check(THEORY / "hello/src", HELLO, ROOT / "build/wasm/proofs/hello.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations for Hello World.")
    # Change the encoded vector and the model together. Byte equality alone
    # would still hold, but execution must disagree with the MIR request.
    with tempfile.TemporaryDirectory() as work:
        inputs = (THEORY / "hello/src/Input.antt").read_text()
        source = hello_project(Path(work), inputs, "")
        wasm = source / "Wasm.antt"
        wasm.write_text(wasm.read_text().replace("little count", "little (count - 1)"))
        result = subprocess.run([ANTT, "check", "--no-cache", source], capture_output=True, text=True)
        log = result.stdout + result.stderr
        if result.returncode != 1 or "TypeMismatch: in `progress`" not in log:
            sys.exit(f"expected a failed proof of the write request\n{log}")
        print("AnTT rejected the shortened write request in the instruction model.")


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
