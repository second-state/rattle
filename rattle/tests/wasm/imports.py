# SPDX-License-Identifier: Apache-2.0

"""Link the runtime's WASI declarations on WasmEdge without building Rattle.

This checks the names and the lowered scalar signatures. The empty entry
point deliberately makes no calls, so it needs no directories or sockets.
"""

import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
# These are instructions or constants supplied by Generator::host.
BUILTINS = {"memory_size", "memory_grow", "thread_locals", "thread_locals_size"}


def signatures(source):
    types = {"u32": "i32", "u64": "i64"}
    source = re.sub(r"//.*", "", source)
    for declaration in re.split(r"\bfn\s+", source)[1:]:
        text = declaration.split(";", 1)[0].strip()
        match = re.fullmatch(r"(\w+)\s*\(([^)]*)\)(?:\s*->\s*(\w+))?", text)
        if not match:
            sys.exit(f"cannot read host declaration: {text}")
        name, params, result = match.groups()
        if name in BUILTINS:
            continue
        words = []
        for param in params.split(","):
            if param.strip():
                ty = param.partition(":")[2].strip()
                if ty not in types:
                    sys.exit(f"{name} has an unsupported parameter: {param}")
                words.append(f"(param {types[ty]})")
        if result:
            if result not in types:
                sys.exit(f"{name} has an unsupported result: {result}")
            words.append(f"(result {types[result]})")
        yield name, " ".join(words)


def main():
    backend = (ROOT / "compiler/backend/wasm/src/generator.rt").read_text()
    host = (ROOT / "library/wasi/src/host.rt").read_text()
    module = re.search(r'const HOST_MODULE: &str = "(\w+)";', backend).group(1)
    names = backend.split("const HOST_FUNCTIONS:", 1)[1].split("];", 1)[0]
    allowed = set(re.findall(r'"(\w+)"', names))
    imports = dict(signatures(host))
    if not imports:
        sys.exit("no WASI declarations found in host.rt")
    if missing := imports.keys() - allowed:
        sys.exit(f"missing WASI imports in the backend: {sorted(missing)}")
    if unused := allowed - imports.keys():
        sys.exit(f"backend names without a runtime declaration: {sorted(unused)}")
    guest = (ROOT / "tests/wasm/host/src/main.rs").read_text()
    if untested := allowed - set(re.findall(r"\bhost::(\w+)\s*\(", guest)):
        sys.exit(f"imports missing from the host test: {sorted(untested)}")

    command = os.environ.get("WASMEDGE", "wasmedge")
    engine = [command] if os.access(command, os.X_OK) else shlex.split(command)
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / "imports.wat"
        lines = [f'  (import "{module}" "{name}" (func {sig}))' for name, sig in imports.items()]
        lines.extend(['  (memory (export "memory") 1)', '  (func (export "_start")))'])
        path.write_text("\n".join(["(module", *lines]))
        command = [*engine, "--wasm-2", "--enable-wat", "--log-level", "error", path]
        if subprocess.run(command).returncode:
            sys.exit("WasmEdge could not link the declared imports")
    print(f"Linked {len(imports)} imports from {module}.")


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        sys.exit(str(error))
