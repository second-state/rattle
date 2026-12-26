#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Package tested modules and the Linux compiler. Verify both archives outside the checkout."""

import gzip
import hashlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import zipfile

from imports import module_imports


ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build/wasm"
SDK = "rattle-wasm-linux-x86_64"
DEMOS = "rattle-wasmedge-demo"
EXAMPLES = ("wasi_http", "web_demo", "wasi_calc", "wasi_text", "wasi_tui")
LIBRARIES = ("core", "os", "access", "global", "alloc", "heap", "std", "wasi")


def files():
    """Only distribute named build outputs and tracked files from the checkout."""
    common = {"LICENSE": ROOT / "LICENSE", "NOTICE": ROOT / "NOTICE",
              "PROJECT-NOTICE": ROOT.parent / "NOTICE"}
    sdk = {"README.md": ROOT / "tests/wasm/SDK.md", "hello.rt": ROOT / "tests/programs/hello/src/main.rt"}
    demo = {"PR-DEMO.md": ROOT / "examples/wasmedge/PR-DEMO.md"}
    for path in ("wasm.sh", "compiler/cli/wasm/targets.py", "build/wasm/compiler/wasm_compiler",
                 "build/compiler/backend/abi/tables/listings/src/lib.rt",
                 "build/compiler/cli/source-hash/src/lib.rt"):
        sdk[path] = ROOT / path
    for lib in LIBRARIES:
        label = f"library/{lib}/BUILD.bazel"
        sdk[label] = ROOT / label
        for ext in ("mir", "rtc", "rti", "label"):
            path = f"build/wasm/libraries/{lib}.{ext}"
            sdk[path] = ROOT / path

    tracked = subprocess.check_output(["git", "ls-files", "-z", "--", "library", "compiler",
                                       "third_party", "examples"], cwd=ROOT, text=True)
    for name in tracked.rstrip("\0").split("\0"):
        source = ROOT / name
        if "third_party" in source.parts and source.name.startswith(("LICENSE", "COPYING", "NOTICE", "UNLICENSE")):
            common["licenses/" + name] = source
        if name.startswith(("examples/web/", "examples/wasi_", "examples/axum_host/handlers/")):
            if source.name == "BUILD.bazel" or source.suffix in {".rt", ".rs"} or "/demo/public/" in name:
                sdk[name] = source
        if name.startswith("examples/web/demo/public/"):
            demo[name.removeprefix("examples/web/demo/")] = source
    for name in EXAMPLES:
        demo[name + ".wasm"] = BUILD / "examples" / (name + ".wasm")
    for name in ("http", "notes", "calc", "text", "tui"):
        path = f"wasmedge/wasmedge-{name}.gif"
        demo[path] = ROOT / "examples" / path
    return common | sdk, common | demo


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pack(sdk, demo, dest):
    # Fixed file order, modes and timestamps keep host metadata out of the downloads.
    archive = dest / (SDK + ".tar.gz")
    with archive.open("wb") as stream, gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode="w") as tar:
        for name, source in sorted(sdk.items()):
            data = source.read_bytes()
            info = tarfile.TarInfo(f"{SDK}/{name}")
            info.mode = 0o755 if name in {"wasm.sh", "build/wasm/compiler/wasm_compiler"} else 0o644
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

    guide = (ROOT / "examples/WASM.md").read_text()
    intro, download = guide.split("## Run the prebuilt demos")
    _, instructions = download.split("<!-- start bundled instructions -->")
    instructions, _ = instructions.split("<!-- end bundled instructions -->")
    guide = intro.replace("(wasmedge/PR-DEMO.md)", "(PR-DEMO.md)") + (
        "## Run the prebuilt demos\n\nInstall [WasmEdge 0.19.0](https://github.com/WasmEdge/WasmEdge/releases/tag/0.19.0) "
        "and run the commands from this directory. The modules were built without the prover. "
        "The WebAssembly backend is experimental.\n" + instructions)
    snippet = dest / "PR-DEMO.md"
    snippet.write_text(demo["PR-DEMO.md"].read_text().replace(
        "wasmedge-sdk-v1", os.environ.get("SDK_TAG") or "wasmedge-sdk-v1"))
    demo["PR-DEMO.md"] = snippet
    checks = "".join(f"{digest(demo[n])}  {n}\n" for n in sorted(demo) if n.endswith(".wasm"))
    bundle = dest / (DEMOS + ".zip")
    with zipfile.ZipFile(bundle, "w") as out:
        for name, source in sorted(demo.items()):
            out.writestr(zipfile.ZipInfo(f"{DEMOS}/{name}"), source.read_bytes(), zipfile.ZIP_DEFLATED)
        for name, text in (("README.md", guide), ("SHA256SUMS", checks)):
            out.writestr(zipfile.ZipInfo(f"{DEMOS}/{name}"), text, zipfile.ZIP_DEFLATED)
    for path in (archive, bundle):
        (dest / (path.name + ".sha256")).write_text(f"{digest(path)}  {path.name}\n")
    return archive, bundle


def verify(archive, bundle, work):
    engine = shutil.which(os.environ.get("WASMEDGE", "wasmedge"))
    if not engine:
        raise SystemExit("Set WASMEDGE to a WasmEdge executable")
    engine = str(Path(engine).absolute())
    # Extract the two archives we just wrote. Exercise paths with spaces, too.
    subprocess.run(["tar", "-xzf", archive], cwd=work, check=True)
    with zipfile.ZipFile(bundle) as z:
        z.extractall(work)
    sdk, demo = work / SDK, work / DEMOS
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=demo, check=True)
    subprocess.run([sdk / "wasm.sh", sdk / "hello.rt", "hello.wasm"], cwd=work, check=True)
    if subprocess.check_output([engine, "hello.wasm"], cwd=work) != b"hello\n":
        raise SystemExit("the SDK hello program did not print hello")
    for name in EXAMPLES:
        folder = "web/demo" if name == "web_demo" else name
        subprocess.run(["./wasm.sh", f"examples/{folder}:{name}", name + ".wasm"], cwd=sdk, check=True)
        if digest(sdk / (name + ".wasm")) != digest(demo / (name + ".wasm")):
            raise SystemExit(f"the SDK did not reproduce {name}.wasm")
    # Compile the exact set the Rust host embeds. Its VM provides no imports.
    subprocess.run(["./wasm.sh", "examples/axum_host/handlers:handlers", "handlers.wasm",
                    "--export", "fibonacci", "--export", "upper", "--export", "reversed",
                    "--export", "count"], cwd=sdk, check=True)
    if module_imports(sdk / "handlers.wasm", "wasi_snapshot_preview1"):
        raise SystemExit("the axum host needs an import-free module")
    called = subprocess.check_output([engine, "--log-level", "error", "--reactor", "handlers.wasm",
                                      "fibonacci", "10"], cwd=sdk, timeout=60)
    if called.split() != [b"1", b"0", b"55", b"0"]:
        raise SystemExit(f"the SDK's exported fibonacci gave {called!r}")
    if len(list((demo / "wasmedge").glob("*.gif"))) != 5 or not (demo / "public/index.html").is_file():
        raise SystemExit("missing demo assets")


def main():
    output = BUILD / "dist"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rattle package ") as folder:
        work = Path(folder)
        archive, bundle = pack(*files(), work)
        verify(archive, bundle, work)
        for path in (archive, bundle, work / "PR-DEMO.md", *work.glob("*.sha256")):
            shutil.move(path, output / path.name)
    print(f"Checked compiler and five reproducible modules in {output}")


if __name__ == "__main__":
    main()
