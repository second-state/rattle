# SPDX-License-Identifier: Apache-2.0

"""Link the runtime's WASI declarations or inspect Rattle's compiled modules.

The default probe has an empty entry point and needs no directories or sockets.
"""

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
# These are instructions or constants supplied by Generator::host.
BUILTINS = {"memory_size", "memory_grow", "thread_locals", "thread_locals_size",
            "default_stack", "run_thread"}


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


def module_imports(path, module):
    """Get the function imports, checking that we accounted for every entry."""
    dump = subprocess.check_output(["wasm-objdump", "-x", "-j", "import", path], text=True)
    count = re.search(r"^Import\[(\d+)\]:", dump, re.MULTILINE)
    names = re.findall(rf"^ - func\[\d+\].* <- {re.escape(module)}\.(\w+)$", dump, re.MULTILINE)
    if not count or len(set(names)) != int(count[1]):
        sys.exit(f"{path}: expected distinct function imports from {module}")
    return set(names)


def check_modules(host, hello, module, expected):
    functions = module_imports(host, module)
    if functions != expected:
        sys.exit(f"{host}: imports differ from host.rt: {sorted(functions ^ expected)}")
    # A program that only prints must remain portable to ordinary preview 1 hosts.
    functions = module_imports(hello, module)
    extensions = {name for name in expected if name.startswith("sock_") or name == "epoll_oneoff"}
    if "fd_write" not in functions or functions - (expected - extensions):
        sys.exit(f"{hello}: unexpected imports for hello: {sorted(functions)}")
    print(f"Verified {len(expected)} host imports and a socket-free hello module.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiled", nargs=2, type=Path, metavar=("HOST", "HELLO"),
                        help="inspect the imports of two compiled modules with WABT")
    args = parser.parse_args()
    backend = (ROOT / "compiler/backend/wasm/src/generator.rt").read_text()
    host = (ROOT / "library/wasi/src/host.rt").read_text()
    module = re.search(r'const HOST_MODULE: &str = "(\w+)";', backend).group(1)
    names = backend.split("const HOST_FUNCTIONS:", 1)[1].split("];", 1)[0]
    backend_names = re.findall(r'"(\w+)"', names)
    allowed = set(backend_names)
    declarations = list(signatures(host))
    imports = dict(declarations)
    if len(allowed) != len(backend_names) or len(imports) != len(declarations):
        sys.exit("duplicate WASI import in the backend or host.rt")
    if not imports:
        sys.exit("no WASI declarations found in host.rt")
    if missing := imports.keys() - allowed:
        sys.exit(f"missing WASI imports in the backend: {sorted(missing)}")
    if unused := allowed - imports.keys():
        sys.exit(f"backend names without a runtime declaration: {sorted(unused)}")
    guest = (ROOT / "tests/wasm/host/src/main.rs").read_text()
    if untested := allowed - set(re.findall(r"\bhost::(\w+)\s*\(", re.sub(r"//.*", "", guest))):
        sys.exit(f"imports missing from the host test: {sorted(untested)}")

    if args.compiled:
        check_modules(*args.compiled, module, allowed)
        return

    command = os.environ.get("WASMEDGE", "wasmedge")
    engine = [command] if os.access(command, os.X_OK) else shlex.split(command)
    if mode := os.environ.get("WASMEDGE_MODE"):
        engine.extend(["--run-mode", mode])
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
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
