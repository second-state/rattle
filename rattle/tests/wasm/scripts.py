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
        executable(self.root / "wasm.sh", '#!/bin/sh\ntouch "$2"\n')
        for name in ("wasi_calc/tests/e2e", "web/tests/e2e", "wasi_http/tests/limits"):
            stub = self.root / f"examples/{name}.py"
            stub.parent.mkdir(parents=True)
            stub.touch()
        runner = executable(self.root / "runner with spaces", """#!/usr/bin/env python3
import socket, sys
if sys.argv[1].endswith("wasi_text.wasm"):
    print(input()[::-1])
elif sys.argv[1].endswith("wasi_tui.wasm"):
    print(input(), "bye")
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
                env = dict(os.environ, WASMEDGE=runner, PORT=str(server.server_port - 1))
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
