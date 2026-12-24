# SPDX-License-Identifier: Apache-2.0
"""Regression tests for the example and container scripts, without a compiler or Docker."""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]


def executable(path, text):
    path.write_text(text)
    path.chmod(0o755)
    return str(path)


class Scripts(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_inventory(self):
        def lines(*args):
            return subprocess.check_output(args, cwd=ROOT, text=True).splitlines()

        files = lines("git", "grep", "-l", "program_test(", "--", "**/BUILD.bazel")
        labels = lines("tests/wasm/run.sh", "--list", *files)
        self.assertTrue(labels)
        self.assertEqual(len(labels), len(set(labels)))
        graph = lines(sys.executable, "compiler/cli/wasm/targets.py", "--crates", *labels)
        crates = {line for line in graph if not line.startswith("\t")}
        self.assertFalse(set(labels) - crates)
        known = set()
        for line in (ROOT / "tests/wasm/unsupported.txt").read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            label, _, reason = line.partition(" ")
            self.assertTrue(reason.strip(), line)
            self.assertNotIn(label, known)
            known.add(label)
        self.assertFalse(known - set(labels), "stale entries in unsupported.txt")
        print(f"Found {len(labels)} tests, {len(crates)} crates, {len(known)} known limitations.")

    def test_stage1_only(self):
        # A Wasm-only bootstrap must leave the full compiler and the later stages intact.
        shutil.copy(ROOT / "bootstrap.sh", self.root)
        (self.root / "bootstrap/mounts").mkdir(parents=True)
        executable(self.root / "bootstrap/mounts/generate.sh", "#!/bin/sh\nexit 0\n")
        (self.root / "bootstrap/steps.sh").write_text("""
build_antt() { :; }
generate_sources() { :; }
compile_with_antt() { echo "${JOBS:-automatic}" > "$1"; }
""")
        build = self.root / "build"
        (build / "stage2").mkdir(parents=True)
        saved = [build / "rattle", build / "stage2/rattle"]
        for path in saved:
            path.write_text("keep")
        compiler = build / "stage1/bootstrap"

        def bootstrap(jobs, memory="4"):
            env = dict(os.environ, JOBS=jobs, JOB_MEMORY=memory)
            return subprocess.run(["./bootstrap.sh", "--stage1"], cwd=self.root, env=env,
                                  capture_output=True, text=True)

        for jobs, expected in [("max", "automatic"), ("3", "3")]:
            bootstrap(jobs).check_returncode()
            self.assertEqual(compiler.read_text().strip(), expected)
        for jobs, memory in [("bogus", "4"), ("0", "4"), ("max", "0")]:
            result = bootstrap(jobs, memory)
            self.assertEqual(result.returncode, 2)
            self.assertIn("JOBS and JOB_MEMORY", result.stderr)
            self.assertEqual(compiler.read_text().strip(), "3")
        for path in saved:
            self.assertEqual(path.read_text(), "keep")

    def test_module_imports(self):
        import imports

        def assemble(name, functions):
            wat = self.root / f"{name}.wat"
            wasm = wat.with_suffix(".wasm")
            lines = [f'(import "wasi_snapshot_preview1" "{f}" (func))' for f in functions]
            wat.write_text("(module " + " ".join(lines) + ")")
            subprocess.run(["wat2wasm", wat, "-o", wasm], check=True)
            return wasm

        expected = {"fd_write", "sock_open_v2"}
        host = assemble("host", expected)
        hello = assemble("hello", ["fd_write"])
        module = "wasi_snapshot_preview1"
        with patch("builtins.print"):
            imports.check_modules(host, hello, module, expected)
        with self.assertRaisesRegex(SystemExit, "imports differ"):
            imports.check_modules(hello, hello, module, expected)
        with self.assertRaisesRegex(SystemExit, "unexpected imports"):
            imports.check_modules(host, host, module, expected)
        duplicate = assemble("duplicate", ["fd_write", "fd_write"])
        with self.assertRaisesRegex(SystemExit, "distinct function imports"):
            imports.module_imports(duplicate, module)

    def test_web_fixtures(self):
        # Substitute the requests only. Exercise the real staging, child startup and cleanup.
        runner = executable(self.root / "web demo", """#!/usr/bin/env python3
import sys, time
print(f"listening on port {sys.argv[1]}, with the files of {sys.argv[2]}", flush=True)
time.sleep(30)
""")
        with patch.object(sys, "path", [str(ROOT), *sys.path]), \
                patch.object(sys, "argv", ["e2e.py", runner, "--runner", ""]):
            from examples.web.tests import e2e

        demo = self.root / "demo"
        shutil.copytree(ROOT / "examples/web/demo/public", demo / "public", symlinks=True,
                        ignore=shutil.ignore_patterns("binary.bin"))
        originals = [demo / name for name in ("secret.txt", "public/binary.bin", "server.log")]
        for path in originals:
            path.write_bytes(b"keep me")
        for fail in (False, True):
            folders = []

            def requests(folder):
                folders.append(folder)
                self.assertEqual((folder / "public/binary.bin").read_bytes(), bytes(range(256)) * 40)
                self.assertEqual((folder / "secret.txt").read_text(), "outside the folder\n")
                if fail:
                    raise OSError("deliberate test failure")

            with patch.multiple(e2e, DEMO=demo, run=requests, failures=[]), \
                    patch("builtins.print"):
                self.assertEqual(e2e.main(), int(fail))
            self.assertEqual(len(folders), 1)
            self.assertFalse(folders[0].exists())
            for path in originals:
                self.assertEqual(path.read_bytes(), b"keep me")

    def test_occupied_port(self):
        # Another service could answer the old probe perfectly.
        class Upper(BaseHTTPRequestHandler):
            def do_POST(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"SOME TEXT")

        script = self.root / "tests/wasm/examples.sh"
        script.parent.mkdir(parents=True)
        shutil.copy(ROOT / "tests/wasm/examples.sh", script)
        shutil.copy(ROOT / "tests/wasm/engine.sh", script.parent)
        executable(self.root / "wasm.sh", '#!/bin/sh\ntouch "$2"\n')
        for name in ("wasi_calc/tests/e2e", "web/tests/e2e", "wasi_http/tests/limits"):
            stub = self.root / f"examples/{name}.py"
            stub.parent.mkdir(parents=True)
            stub.touch()
        runner = executable(self.root / "runner with spaces", """#!/usr/bin/env python3
import socket, sys
assert sys.argv[1:5] == ["--log-level", "error", "--run-mode", "interpreter"]
del sys.argv[1:5]
if sys.argv[1].endswith("wasi_text.wasm"):
    print(input()[::-1])
elif sys.argv[1].endswith("wasi_tui.wasm"):
    print(input(), "4/4 done", "nothing to do", "bye")
else:
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", int(sys.argv[2])))
        except OSError:
            sys.exit("test child could not bind")
""")
        with HTTPServer(("127.0.0.1", 0), Upper) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                env = dict(os.environ, WASMEDGE=runner, PORT=str(server.server_port - 1),
                           WASMEDGE_MODE="interpreter")
                result = subprocess.run([script], env=env, capture_output=True, text=True, timeout=5)
            finally:
                server.shutdown()
                thread.join()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("test child could not bind", result.stderr)
        self.assertNotIn("the examples pass", result.stdout)

    def test_container_user(self):
        executable(self.root / "docker", """#!/bin/sh
case "$1" in
    info) echo "$SECURITY" ;;
    build) echo "$@" > "$LOG" ;;
    run) echo "$@" >> "$LOG" ;;
esac
""")
        log = self.root / "options"
        for security, uid, gid in [("[]", os.getuid(), os.getgid()), ('["name=rootless"]', 0, 0)]:
            env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}", SECURITY=security, LOG=str(log))
            subprocess.run([ROOT / "tests/wasm/container/run.sh", "id"], env=env, check=True)
            build, run = log.read_text().splitlines()
            self.assertIn(f"--build-arg USER_ID={uid} --build-arg GROUP_ID={gid}", build)
            self.assertIn(f"rattle-cache-{uid}-{gid}:/home/rattle/.cache", run)
            self.assertTrue(run.endswith(f"rattle-wasm:{uid}-{gid} id"))


if __name__ == "__main__":
    unittest.main()
