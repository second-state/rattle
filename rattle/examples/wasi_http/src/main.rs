// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! An HTTP server, to compile to WebAssembly and run in WasmEdge. The business logic is `answer`,
//! which is plain Rattle: it gets a request's path and body, and gives what to send back.
//!
//! ```sh
//! wasmedge http.wasm 8080
//! curl -d 'some text' http://127.0.0.1:8080/echo
//! curl -d 'some text' http://127.0.0.1:8080/upper
//! curl 'http://127.0.0.1:8080/echo?text=hello'
//! ```
//!
//! A browser at http://127.0.0.1:8080/ gets a page with a form that calls those.
//!
//! It answers one connection at a time, since WebAssembly there has no threads.

use std::env;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};

struct Request {
    method: String,
    path: String,
    body: Vec<u8>,
}

/// Reads a request: its first line, its headers up to an empty line, and then as many bytes as
/// `Content-Length` says.
fn read_request(stream: &TcpStream) -> io::Result<Option<Request>> {
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    if reader.read_line(&mut line)? == 0 {
        return Ok(None);
    }
    let mut words = line.split_whitespace();
    let method = String::from(words.next().unwrap_or(""));
    let path = String::from(words.next().unwrap_or("/"));
    let mut length = 0;
    loop {
        let mut header = String::new();
        if reader.read_line(&mut header)? == 0 || header.trim().is_empty() {
            break;
        }
        if let Some((name, value)) = header.split_once(':')
            && name.trim().eq_ignore_ascii_case("content-length")
        {
            length = value.trim().parse().unwrap_or(0);
        }
    }
    let mut body = vec![0; length];
    reader.read_exact(&mut body)?;
    Ok(Some(Request { method, path, body }))
}

fn respond(stream: &mut TcpStream, status: &str, kind: &str, body: &[u8]) -> io::Result<()> {
    let head = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    stream.write_all(head.as_bytes())?;
    stream.write_all(body)?;
    stream.flush()
}

/// The page that a browser gets: a form, and a script that posts its text and shows the answer.
const PAGE: &str = r#"<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Rattle in WasmEdge</title>
<style>
  body { font: 16px system-ui, sans-serif; max-width: 40rem; margin: 3rem auto; padding: 0 1rem; }
  textarea { width: 100%; height: 6rem; font: inherit; }
  button { font: inherit; margin: 0.5rem 0.5rem 0.5rem 0; padding: 0.3rem 0.9rem; }
  pre { background: #f2f2f2; padding: 1rem; min-height: 3rem; white-space: pre-wrap; }
</style>
</head>
<body>
<h1>Rattle in WasmEdge</h1>
<p>This page comes from a WebAssembly module written in Rattle. Each button posts the text to it.</p>
<textarea id="text">Hello from the browser</textarea><br>
<button data-path="/echo">Echo</button>
<button data-path="/upper">Upper case</button>
<button data-path="/reverse">Reverse</button>
<button data-path="/count">Count</button>
<pre id="answer"></pre>
<script>
for (const button of document.querySelectorAll("button")) {
  button.onclick = async () => {
    const answer = await fetch(button.dataset.path, { method: "POST", body: document.getElementById("text").value });
    document.getElementById("answer").textContent = await answer.text();
  };
}
</script>
</body>
</html>
"#;

/// The business logic: what a path makes of a text. `None` is for a path that nothing answers.
fn answer(path: &str, text: &str) -> Option<String> {
    match path {
        "/echo" => Some(String::from(text)),
        "/upper" => Some(text.to_uppercase()),
        "/reverse" => Some(text.chars().rev().collect()),
        "/count" => Some(format!(
            "{} lines, {} words, {} characters\n",
            text.lines().count(),
            text.split_whitespace().count(),
            text.chars().count()
        )),
        _ => None,
    }
}

/// The text of a query like `text=some+words%21`.
fn query_text(query: &str) -> String {
    let mut bytes = Vec::new();
    for pair in query.split('&') {
        let Some(("text", value)) = pair.split_once('=') else {
            continue;
        };
        let value = value.as_bytes();
        let mut index = 0;
        while index < value.len() {
            let hex = |byte: u8| (byte as char).to_digit(16);
            match value[index] {
                b'+' => bytes.push(b' '),
                b'%' if index + 2 < value.len() && hex(value[index + 1]).is_some() && hex(value[index + 2]).is_some() => {
                    bytes.push((hex(value[index + 1]).unwrap_or(0) * 16 + hex(value[index + 2]).unwrap_or(0)) as u8);
                    index += 2;
                }
                byte => bytes.push(byte),
            }
            index += 1;
        }
    }
    String::from_utf8_lossy(&bytes).into_owned()
}

fn handle(mut stream: TcpStream, served: u64) -> io::Result<()> {
    let Some(request) = read_request(&stream)? else {
        return Ok(());
    };
    println!("{} {}", request.method, request.path);
    let (path, query) = request.path.split_once('?').unwrap_or((request.path.as_str(), ""));
    let text = match request.method.as_str() {
        "POST" => String::from_utf8_lossy(&request.body).into_owned(),
        "GET" => query_text(query),
        _ => return respond(&mut stream, "405 Method Not Allowed", "text/plain", b"method not allowed\n"),
    };
    match (request.method.as_str(), path) {
        ("GET", "/") => respond(&mut stream, "200 OK", "text/html; charset=utf-8", PAGE.as_bytes()),
        ("GET", "/health") => {
            let body = format!("{{\"status\":\"ok\",\"served\":{served}}}\n");
            respond(&mut stream, "200 OK", "application/json", body.as_bytes())
        }
        _ => match answer(path, &text) {
            Some(body) => respond(&mut stream, "200 OK", "text/plain; charset=utf-8", body.as_bytes()),
            None => respond(&mut stream, "404 Not Found", "text/plain", b"not found\n"),
        },
    }
}

fn main() -> io::Result<()> {
    let port = env::args().nth(1).and_then(|it| it.parse().ok()).unwrap_or(8080u16);
    let listener = TcpListener::bind(("0.0.0.0", port))?;
    println!("listening on port {port}");
    let mut served = 0;
    for stream in listener.incoming() {
        match stream.and_then(|stream| handle(stream, served)) {
            Ok(()) => served += 1,
            Err(error) => eprintln!("a connection failed: {error}"),
        }
    }
    Ok(())
}
