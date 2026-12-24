#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""e2e.py MODULE [--runner wasmedge] [--port 18080]

End-to-end tests of `web`: starts the demonstration (a WebAssembly module, run by WasmEdge) with
a temporary copy of its files, sends it requests over TCP, and checks each answer. It exits with 1 if any
check fails. Pass `--runner ""` to run MODULE as a native executable."""
import http.client, json, os, shutil, socket, subprocess, sys, tempfile, time
from pathlib import Path

ARGS = sys.argv[1:]
def option(name, default):
    return ARGS[ARGS.index(name) + 1] if name in ARGS else default

MODULE = os.path.abspath(ARGS[0])
RUNNER = option("--runner", "wasmedge")
if os.path.dirname(RUNNER):
    RUNNER = os.path.abspath(RUNNER)
PORT = int(option("--port", "18080"))
DEMO = Path(__file__).resolve().parents[1] / "demo"

failures, passed = [], 0

def check(name, got, want):
    global passed
    if got == want:
        passed += 1
    else:
        failures.append(name)
        print(f"FAIL {name}\n   got  {got!r}\n   want {want!r}")

def request(method, target, body=None, headers=None):
    """One request, by Python's client. Gives the status, the headers in lower case, and the body."""
    if isinstance(body, str):
        body = body.encode()
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    connection.request(method, target, body=body, headers=headers or {})
    response = connection.getresponse()
    result = (response.status, {name.lower(): value for name, value in response.getheaders()}, response.read())
    connection.close()
    return result

def raw(data, wait_for_close=True):
    """Sends bytes as they are, and gives all that comes back."""
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        connection.sendall(data)
        chunks = []
        while True:
            chunk = connection.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks)

def status_of(answer):
    return int(answer.split(b" ", 2)[1]) if answer.startswith(b"HTTP/1.1 ") else None

def text(method, target, body=None, headers=None):
    status, _, got = request(method, target, body, headers)
    return status, got.decode()

def run(folder):
    # ---- Functions ----
    check("a literal route", text("GET", "/hello"), (200, "Hello, you!\n"))
    check("a parameter", text("GET", "/hello/Ada"), (200, "Hello, Ada!\n"))
    check("a parameter and a query", text("GET", "/hello/Ada?greeting=Good+day"), (200, "Good day, Ada!\n"))
    check("a decoded parameter", text("GET", "/hello/J%C3%BCrgen%20M"), (200, "Hello, Jürgen M!\n"))
    check("a decoded query", text("GET", "/hello/x?greeting=%C2%A1Hola%21"), (200, "¡Hola!, x!\n"))
    check("a trailing slash", text("GET", "/hello/Ada/"), (200, "Hello, Ada!\n"))
    check("a parameter can't be empty", text("GET", "/hello//")[0], 200)  # the same as /hello
    check("too many parts", text("GET", "/hello/a/b")[0], 404)

    status, headers, body = request("GET", "/hello/Ada")
    check("a text's type", headers.get("content-type"), "text/plain; charset=utf-8")
    check("the length", headers.get("content-length"), str(len(body)))
    check("the connection closes", headers.get("connection"), "close")
    check("an `after` adds a header", headers.get("server"), "rattle-web")

    check("the rest of a path", text("GET", "/guide/routing/patterns"), (200, "the page `routing/patterns` of the guide\n"))
    check("an empty rest", text("GET", "/guide"), (200, "the page `` of the guide\n"))
    check("a literal beats a rest", text("GET", "/guide/latest"), (200, "the latest guide\n"))

    status, headers, body = request("GET", "/search?q=three+small+words&other=1")
    check("JSON's status and type", (status, headers.get("content-type")), (200, "application/json"))
    check("JSON's body", json.loads(body), {"query": "three small words", "words": 3})
    check("JSON escapes", json.loads(request("GET", "/search?q=%22quoted%22%0Aline%5C")[2])["query"], '"quoted"\nline\\')
    check("a missing query", text("GET", "/search")[0], 400)

    status, headers, body = request("POST", "/echo", b"\x00\x01binary\xff", {"Content-Type": "application/x-thing"})
    check("an echoed body", (status, body, headers.get("content-type")), (200, b"\x00\x01binary\xff", "application/x-thing"))
    check("an empty body", request("POST", "/echo", b"")[2], b"")
    large = bytes(range(256)) * 200
    check("a body of 51,200 bytes", request("POST", "/echo", large)[2] == large, True)

    form = "name=Ada+Lovelace&email=ada%40example.org"
    check("a form", text("POST", "/signup", form, {"Content-Type": "application/x-www-form-urlencoded"}),
          (200, "<p>Welcome, Ada Lovelace. We will write to ada@example.org.</p>\n"))
    check("a form's text is escaped", text("POST", "/signup", "name=%3Cb%3E&email=a%26b")[1],
          "<p>Welcome, &lt;b&gt;. We will write to a&amp;b.</p>\n")
    check("a form with a field missing", text("POST", "/signup", "name=Ada")[0], 400)

    status, headers, body = request("GET", "/old-home")
    check("a redirect", (status, headers.get("location"), body), (303, "/", b""))

    # ---- Methods ----
    status, headers, body = request("POST", "/hello")
    check("a method with no handler", (status, headers.get("allow")), (405, "GET, HEAD"))
    status, headers, _ = request("PUT", "/api/notes")
    check("the methods allowed", (status, headers.get("allow")), (405, "GET, POST, HEAD"))
    status, headers, body = request("HEAD", "/hello/Ada")
    check("HEAD has GET's headers and no body", (status, headers.get("content-length"), body), (200, "12", b""))
    check("OPTIONS has no handler", request("OPTIONS", "/hello")[0], 405)

    # ---- State, in a closure ----
    check("no notes at first", json.loads(request("GET", "/api/notes")[2]), [])
    status, headers, body = request("POST", "/api/notes", "buy milk")
    check("a note is created", (status, headers.get("location"), json.loads(body)), (201, "/api/notes/1", {"id": 1, "text": "buy milk"}))
    status, headers, body = request("POST", "/api/notes", 'say "hi" – ünïcode')
    check("a second note", (status, json.loads(body)), (201, {"id": 2, "text": 'say "hi" – ünïcode'}))
    check("the notes are listed", json.loads(request("GET", "/api/notes")[2]),
          [{"id": 1, "text": "buy milk"}, {"id": 2, "text": 'say "hi" – ünïcode'}])
    check("one note", json.loads(request("GET", "/api/notes/2")[2]), {"id": 2, "text": 'say "hi" – ünïcode'})
    check("a note that isn't there", request("GET", "/api/notes/9")[0], 404)
    check("an id that isn't a number", request("GET", "/api/notes/two")[0], 400)
    check("an empty note", request("POST", "/api/notes", "  \n")[0], 400)
    check("a note is removed", request("DELETE", "/api/notes/1")[0::2], (204, b""))
    check("it is removed once", request("DELETE", "/api/notes/1")[0], 404)
    check("the other note stays", json.loads(request("GET", "/api/notes")[2]), [{"id": 2, "text": 'say "hi" – ünïcode'}])
    check("ids aren't used again", json.loads(request("POST", "/api/notes", "third")[2])["id"], 3)

    # ---- A `before` ----
    check("a guarded path, with no token", text("GET", "/admin/stats"), (401, "this needs a token\n"))
    check("a guarded path, with a wrong token", request("GET", "/admin/stats", headers={"X-Token": "guess"})[0], 401)
    check("a guarded path, with the token", json.loads(request("GET", "/admin/stats", headers={"x-TOKEN": "letmein"})[2]), {"secret": 42})
    check("the guard covers paths with no route", request("GET", "/admin/other")[0], 401)
    check("an `after` runs on a refusal too", request("GET", "/admin/stats")[1].get("server"), "rattle-web")
    # Each spelling that the router takes for the guarded route needs the token too.
    for spelling in ["//admin/stats", "/admin//stats", "///admin///stats", "/admin/stats/", "//admin/stats//",
                     "/%2Fadmin/stats", "/%61dmin/stats", "/admin%2Fstats", "//admin/stats?x=1", "//admin"]:
        check("the guard covers `%s`" % spelling, request("GET", spelling)[0], 401)
        check("the guard lets `%s` in with the token" % spelling,
              request("GET", spelling, headers={"X-Token": "letmein"})[0] in (200, 404), True)
    check("a spelling of the guarded route, with the token",
          json.loads(request("GET", "//admin//stats/", headers={"X-Token": "letmein"})[2]), {"secret": 42})
    check("a path that only starts like the guarded one", request("GET", "/administrator")[0], 404)

    # ---- Files ----
    def file(name):
        return (folder / "public" / name).read_bytes()
    status, headers, body = request("GET", "/")
    check("the folder's index", (status, headers.get("content-type"), body), (200, "text/html; charset=utf-8", file("index.html")))
    status, headers, body = request("GET", "/css/site.css")
    check("a style sheet", (status, headers.get("content-type"), body), (200, "text/css; charset=utf-8", file("css/site.css")))
    status, headers, body = request("GET", "/js/app.js")
    check("a script", (status, headers.get("content-type"), body), (200, "text/javascript; charset=utf-8", file("js/app.js")))
    check("a text file", request("GET", "/notes.txt")[2], file("notes.txt"))
    check("a file with a query", request("GET", "/notes.txt?version=2")[2], file("notes.txt"))
    check("a folder's index", request("GET", "/docs/")[2], file("docs/index.html"))
    check("a folder with no slash", request("GET", "/docs")[2], file("docs/index.html"))
    status, headers, body = request("HEAD", "/notes.txt")
    check("HEAD of a file", (status, headers.get("content-length"), body), (200, str(len(file("notes.txt"))), b""))
    check("a file that isn't there", text("GET", "/css/none.css"), (404, "<h1>Nothing at /css/none.css</h1>\n"))
    check("a folder with no index", request("GET", "/css")[0], 404)
    status, headers, _ = request("POST", "/notes.txt", "x")
    check("a file takes only GET and HEAD", (status, headers.get("allow")), (405, "GET, HEAD"))
    status, headers, body = request("GET", "/binary.bin")
    check("a binary file", (status, headers.get("content-type"), body), (200, "application/octet-stream", bytes(range(256)) * 40))

    # ---- No path leaves the folder ----
    secret = b"outside the folder"
    for target in ["/../secret.txt", "/css/../../secret.txt", "/%2e%2e/secret.txt", "/css/%2E%2E/%2E%2E/secret.txt",
                   "/..%2fsecret.txt", "/css/..%5c..%5csecret.txt", "/./../secret.txt", "/docs/..", "/..",
                   "/css//../../secret.txt", "/notes.txt%00.html", "/css/..%2F..%2Fsecret.txt"]:
        answer = raw(f"GET {target} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        check(f"no way out by {target}", (status_of(answer), secret in answer), (404, False))
    check("the file outside is there", (folder / "secret.txt").read_bytes().strip(), secret)
    check("two dots in a name are fine", request("GET", "/notes..txt")[0], 404)
    check("a dot part is fine", request("GET", "/./notes.txt")[2], file("notes.txt"))

    # ---- The fallback ----
    status, headers, body = request("GET", "/no/such/page")
    check("the fallback", (status, headers.get("content-type"), body), (404, "text/html; charset=utf-8", b"<h1>Nothing at /no/such/page</h1>\n"))
    check("the fallback escapes the path", request("GET", "/%3Cscript%3E")[2], b"<h1>Nothing at /&lt;script&gt;</h1>\n")

    # ---- Requests that are refused ----
    check("no version", status_of(raw(b"GET /hello\r\n\r\n")), 400)
    check("too many words", status_of(raw(b"GET /hello and more HTTP/1.1\r\n\r\n")), 400)
    check("another protocol", status_of(raw(b"GET /hello HTTP/2.0\r\n\r\n")), 505)
    check("an unknown method", status_of(raw(b"BREW /hello HTTP/1.1\r\n\r\n")), 501)
    check("a target that isn't a path", status_of(raw(b"GET http://x/hello HTTP/1.1\r\n\r\n")), 400)
    check("a header with no colon", status_of(raw(b"GET /hello HTTP/1.1\r\nbroken\r\n\r\n")), 400)
    check("a length that isn't a number", status_of(raw(b"POST /echo HTTP/1.1\r\nContent-Length: ten\r\n\r\n")), 400)
    check("a chunked body", status_of(raw(b"POST /echo HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n")), 501)
    check("a body over the limit", status_of(raw(b"POST /echo HTTP/1.1\r\nContent-Length: 70000\r\n\r\n")), 413)
    check("a body at the limit", request("POST", "/echo", b"x" * 65536)[0], 200)
    check("a head that is too large", status_of(raw(b"GET /hello HTTP/1.1\r\nX-Long: " + b"a" * 20000 + b"\r\n\r\n")), 431)
    check("a line that never ends", status_of(raw(b"GET /" + b"a" * 20000)), 431)
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        connection.sendall(b"POST /echo HTTP/1.1\r\nContent-Length: 10\r\n\r\nshort")
        connection.shutdown(socket.SHUT_WR)
        check("a body that is cut short", status_of(connection.recv(65536)), 400)
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        connection.shutdown(socket.SHUT_WR)
        check("a connection that says nothing", connection.recv(65536), b"")

    # ---- Other forms of a request ----
    check("HTTP/1.0", status_of(raw(b"GET /hello HTTP/1.0\r\n\r\n")), 200)
    check("bare line feeds", raw(b"GET /hello/lf HTTP/1.1\nHost: x\n\n").endswith(b"\r\n\r\nHello, lf!\n"), True)
    check("a header's case and spaces", raw(b"POST /echo HTTP/1.1\r\ncontent-LENGTH:   3  \r\n\r\nabc").endswith(b"\r\n\r\nabc"), True)
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        for piece in [b"GET /hel", b"lo/slow HT", b"TP/1.1\r\nHo", b"st: x\r\n", b"\r\n"]:
            connection.sendall(piece)
            time.sleep(0.05)
        check("a request in pieces", connection.recv(65536).endswith(b"Hello, slow!\n"), True)
    check("an answer's first line", raw(b"GET /hello HTTP/1.1\r\n\r\n").split(b"\r\n")[0], b"HTTP/1.1 200 OK")
    check("a refusal's first line", raw(b"GET /nope/x HTTP/1.1\r\n\r\n").split(b"\r\n")[0], b"HTTP/1.1 404 Not Found")

    # ---- A client that stalls ----
    started = time.time()
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        connection.sendall(b"GET /hello HTTP/1.1\r\nHost: x\r\n")
        check("a request that stalls", status_of(connection.recv(65536)), 408)
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        connection.sendall(b"POST /echo HTTP/1.1\r\nContent-Length: 10\r\n\r\nshort")
        check("a body that stalls", status_of(connection.recv(65536)), 408)
    with socket.create_connection(("127.0.0.1", PORT), timeout=10) as connection:
        check("a connection that stays silent", status_of(connection.recv(65536)), 408)
    check("each waits about 2 seconds", 5 < time.time() - started < 9, True)
    check("the next request is answered", text("GET", "/hello"), (200, "Hello, you!\n"))

    # ---- It goes on ----
    for index in range(200):
        if text("GET", f"/hello/{index}") != (200, f"Hello, {index}!\n"):
            check(f"request {index} of 200", False, True)
            break
    else:
        check("200 requests in a row", True, True)
    check("the notes are still there", len(json.loads(request("GET", "/api/notes")[2])), 2)

def exercise(folder):
    # Stage only the assets we check. In particular, never open a local binary.bin for writing.
    for name in ["index.html", "notes.txt", "css/site.css", "js/app.js", "docs/index.html"]:
        target = folder / "public" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEMO / "public" / name, target)
    (folder / "public/binary.bin").write_bytes(bytes(range(256)) * 40)
    (folder / "secret.txt").write_text("outside the folder\n")
    command = ([RUNNER, "--dir", ".:."] if RUNNER else []) + [MODULE, str(PORT), "public"]
    log = folder / "server.log"
    with log.open("wb") as output:
        server = subprocess.Popen(command, cwd=folder, stdout=output, stderr=subprocess.STDOUT)
    try:
        ready = f"listening on port {PORT}, with the files of public"
        # JIT compiles the web framework before binding the listener.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError(f"server exited with {server.returncode} before listening")
            if ready in log.read_text(errors="replace").splitlines():
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("server did not start within 60 seconds")
        run(folder)
        if server.poll() is not None:
            raise RuntimeError(f"server exited with {server.returncode}")
    finally:
        server.kill()
        server.wait()

def main():
    with tempfile.TemporaryDirectory() as work:
        folder = Path(work)
        try:
            exercise(folder)
        except Exception as error:
            failures.append(f"the tests stopped: {error!r}")
            print(f"FAIL {failures[-1]}")
        log = folder / "server.log"
        if failures and log.exists():
            print(log.read_text(errors="replace"), file=sys.stderr)
    print(f"{passed} passed, {len(failures)} failed")
    return 1 if failures else 0

if __name__ == "__main__":
    sys.exit(main())
