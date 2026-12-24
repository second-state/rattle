# SPDX-License-Identifier: Apache-2.0
"""Check all refinement proofs and verify that a false claim is rejected."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "compiler/cli/wasm"))
from checker import ANTT, ROOT, THEORY, check, project


def main():
    report = check(THEORY / "src", {"RattleWasm"}, ROOT / "build/wasm/proofs/refinement.json")
    print(f"AnTT accepted {report['sums']['admitted']} declarations without holes or axioms.")
    with tempfile.TemporaryDirectory() as work:
        source = project(Path(work), """from RattleWasm use finish, proc_exit
from std.Path use refl, ◌≡◌

example : finish 1040 1024 3 ≡ proc_exit 3
example = refl
""")
        check(source, {"WasmCertificate", "RattleWasm"})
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
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
