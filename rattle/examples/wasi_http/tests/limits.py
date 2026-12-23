#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""limits.py PORT

Tests the limits of the HTTP server that listens on this port of this machine: it refuses a request whose
headers or body are too long, or whose length is no number, gives up on a client that stalls, and answers
the next request after each. It exits with 1 if any check fails."""
import socket, sys, time, urllib.request

port = int(sys.argv[1])

def raw(data, wait=10):
    """What the server answers to these bytes: its status line, or what went wrong."""
    with socket.create_connection(("127.0.0.1", port), timeout=wait) as link:
        try:
            link.sendall(data)
            got = b""
            while b"\r\n" not in got:
                more = link.recv(4096)
                if not more:
                    break
                got += more
        except OSError as error:
            return f"error: {error}"
    return got.split(b"\r\n")[0].decode()

def upper():
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/upper", b"some text", timeout=10) as answer:
        return answer.read().decode()

for attempt in range(50):
    try:
        upper()
        break
    except OSError:
        time.sleep(0.2)

checks = [
    ("a body that is too long", raw(b"POST /echo HTTP/1.1\r\nContent-Length: 99999999999\r\n\r\n"), "HTTP/1.1 413 Content Too Large"),
    ("a length that is no number", raw(b"POST /echo HTTP/1.1\r\nContent-Length: lots\r\n\r\n"), "HTTP/1.1 400 Bad Request"),
    ("a length below zero", raw(b"POST /echo HTTP/1.1\r\nContent-Length: -1\r\n\r\n"), "HTTP/1.1 400 Bad Request"),
    ("headers that are too long", raw(b"GET / HTTP/1.1\r\n" + b"X-Filler: " + b"a" * 20000 + b"\r\n\r\n"), "HTTP/1.1 431 Request Header Fields Too Large"),
    ("a first line that never ends", raw(b"GET /" + b"a" * 20000), "HTTP/1.1 431 Request Header Fields Too Large"),
    ("a request that stalls in its headers", raw(b"GET / HTTP/1.1\r\nHost: x\r\n"), "HTTP/1.1 408 Request Timeout"),
    ("a request that stalls in its body", raw(b"POST /echo HTTP/1.1\r\nContent-Length: 10\r\n\r\nabc"), "HTTP/1.1 408 Request Timeout"),
    ("a request after those", upper(), "SOME TEXT"),
]
failed = [name for name, got, want in checks if got != want]
for name, got, want in checks:
    if got != want:
        print(f"FAIL {name}\n   got  {got!r}\n   want {want!r}")
print(f"{len(checks) - len(failed)} passed, {len(failed)} failed")
sys.exit(1 if failed else 0)
