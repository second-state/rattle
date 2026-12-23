# `web`: an HTTP framework in Rattle

A `Router` maps paths to functions and to folders of files, in the style of Axum, and `serve` answers requests with it. It needs only the standard library, so the same code is a Linux executable and, compiled by [the WebAssembly backend](../../compiler/backend/wasm/README.md), a module for WasmEdge.

```rust
use web::{Request, Response, Router, get, json};

fn show_user(request: &Request) -> Response {
    let id = request.param("id").unwrap_or("");
    Response::json(json::object(&[("id", json::string(id))]))
}

fn main() -> std::io::Result<()> {
    let app = Router::new()
        .route("/", get(|_| Response::html("<h1>Hello</h1>")))
        .route("/users/:id", get(show_user).delete(|_| Response::new(204)))
        .route("/assets/*path", get(|request: &Request| Response::text(request.param("path").unwrap_or(""))))
        .files("/static", "public")
        .fallback(|_| Response::text("nothing here\n").status(404));
    web::serve(std::net::TcpListener::bind(("0.0.0.0", 8080))?, &app)
}
```

## What it has

| | |
|---|---|
| Routes | `route(pattern, get(f).post(g))`, with `get`, `post`, `put`, `patch`, `delete` and `any`. A handler is a function or a closure, `Fn(&Request) -> Response`, so it can hold state. |
| Patterns | `:name` is one part of the path and `*name` is all the rest. Of two patterns that match, the one with more literal parts answers, so `/guide/latest` comes before `/guide/*page`. |
| Requests | `param`, `query`, `header`, `text`, `form` and the `body`. The path and the query are percent-decoded. |
| Responses | `Response::text`, `html`, `json`, `bytes`, `redirect` and `not_found`, then `.status(..)` and `.header(..)`. `json::string`, `object` and `array` write JSON. |
| Files | `files(prefix, folder)` serves a folder: the type by the file's extension, `index.html` for a folder, `GET` and `HEAD` only. |
| Hooks | `before` can answer a request before it is routed, as a guard does. It sees the path that the routes see, without empty parts, so `//admin/stats` is `/admin/stats` for both; `Request::segments` gives its parts. `after` sees every answer, to log it or to add a header. |
| Limits | A body over `body_limit` gets 413, a head over 16 KiB gets 431, and a client that stalls for `read_timeout` seconds gets 408. |
| Methods | A path with no handler for the method gets 405 and `Allow`. `HEAD` is answered as `GET` is, without the body. |

It answers one connection at a time and closes it, has no TLS, and reads a body only with its `Content-Length`. `Router::handle` takes a `Request` and gives the `Response` with no socket, for tests.

## The crates

| Crate | Source | Proofs |
|---|---|---|
| [`web_paths`](paths) | Plain Rattle | Proved, against a specification |
| [`web`](src) | The [Rust dialect](../../tests/dialect/README.md) | Proved safe: it may panic, and it can't corrupt memory |
| [`web_demo`](demo) | The Rust dialect | The same |

### No path leaves the folder

`files` opens only a path that `web_paths::is_safe` accepts, and that function is proved:

```rattle
#[total]
pub fn is_safe(path: &[u8]) -> bool
    ensures { result ≡ specs.safe path.now }
```

[`paths/specs/Lib.antt`](paths/specs/Lib.antt) defines `safe` as a scan of the bytes, and [`paths/proofs/Lib.antt`](paths/proofs/Lib.antt) proves what that definition means, for every path:

```antt
pub dots-inside   : (before after : List ℕ) → safe (before ++ ([ 47, 46, 46, 47 ] ++ after)) ≡ false   -- …/../…
pub dots-at-start : (after : List ℕ) → safe ([ 46, 46, 47 ] ++ after) ≡ false                          -- ../…
pub dots-at-end   : (before : List ℕ) → safe (before ++ [ 47, 46, 46 ]) ≡ false                        -- …/..
pub byte-refuses  : (state byte : ℕ) → (byte ≡ 0) ⊎ (byte ≡ 92) → step state byte ≡ 4                  -- a null, a backslash
```

So the function that the server calls refuses every path with a `..` part. What the proofs don't cover is the rest of the way: that `files` calls it on the right text, and symbolic links inside the folder. The tests below try twelve ways out.

## Building, proving and testing

```sh
bazel run //examples/web/paths:web_paths.dev    # the open goals of the proved crate, in seconds
bazel build //examples/web/...                  # checks every proof, and links demo/web_demo
python3 examples/web/tests/e2e.py bazel-bin/examples/web/demo/web_demo --runner ""
```

For WasmEdge, `wasm.sh` compiles the demonstration with the crates below it:

```sh
./wasm.sh setup build/rattle    # once
./wasm.sh examples/web/demo:web_demo web_demo.wasm
python3 examples/web/tests/e2e.py web_demo.wasm --runner wasmedge
wasmedge --dir public:examples/web/demo/public web_demo.wasm 8080 public
```

[`tests/e2e.py`](tests/e2e.py) starts the demonstration in a temporary directory with copies of the public assets. It waits for the server to bind its port and prints the server log on failure. Its 125 checks cover routes, parameters, methods, state, hooks, files, paths that try to leave the folder, malformed and oversized requests, clients that stall, and 200 requests in a row.

The demonstration in [`demo`](demo/src/main.rs) has pages, a JSON API that keeps notes in memory, a guarded path, and a folder of files with a page that uses the API.
