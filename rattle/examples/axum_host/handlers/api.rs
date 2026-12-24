// SPDX-License-Identifier: Apache-2.0

//! A request handler in Rattle's Rust dialect, for a host that embeds WasmEdge.
//!
//! The host starts this module once for each request. The arguments are the method, the path and the query
//! as the client sent it, and the standard input is the body. The answer goes to the standard output: a
//! line with the status, a line with the content type, and then the body.
//!
//! ```sh
//! wasmedge api.wasm GET /hello name=Rattle
//! echo "red blue red" | wasmedge api.wasm POST /words
//! ```

use std::collections::BTreeMap;
use std::env;
use std::io::{self, Read, Write};

/// The most bytes of a body that a request may have. The host refuses more before it starts the module.
const MOST_BYTES: usize = 64 * 1024;

struct Answer {
    status: u16,
    kind: &'static str,
    body: String,
}

fn text(status: u16, body: String) -> Answer {
    Answer { status, kind: "text/plain; charset=utf-8", body }
}

fn json(body: String) -> Answer {
    Answer { status: 200, kind: "application/json", body }
}

/// A JSON string, with its quotes.
fn quoted(value: &str) -> String {
    let mut written = String::from("\"");
    for letter in value.chars() {
        match letter {
            '"' => written.push_str("\\\""),
            '\\' => written.push_str("\\\\"),
            '\n' => written.push_str("\\n"),
            '\r' => written.push_str("\\r"),
            '\t' => written.push_str("\\t"),
            it if (it as u32) < 0x20 => written.push_str(&format!("\\u{:04x}", it as u32)),
            it => written.push(it),
        }
    }
    written.push('"');
    written
}

/// What a query's `%41` and `+` stand for.
fn decoded(value: &str) -> String {
    let bytes = value.as_bytes();
    let hex = |byte: u8| (byte as char).to_digit(16);
    let mut out = Vec::new();
    let mut at = 0;
    while at < bytes.len() {
        let byte = bytes[at];
        if byte == b'%' && at + 2 < bytes.len() {
            if let (Some(high), Some(low)) = (hex(bytes[at + 1]), hex(bytes[at + 2])) {
                out.push((high * 16 + low) as u8);
                at += 3;
                continue;
            }
        }
        out.push(if byte == b'+' { b' ' } else { byte });
        at += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// The value of a query's first field of this name.
fn field(query: &str, name: &str) -> Option<String> {
    for pair in query.split('&') {
        let (key, value) = pair.split_once('=').unwrap_or((pair, ""));
        if decoded(key) == name {
            return Some(decoded(value));
        }
    }
    None
}

fn hello(query: &str) -> Answer {
    let name = field(query, "name").filter(|it| !it.trim().is_empty()).unwrap_or_else(|| String::from("world"));
    text(200, format!("Hello, {}, from Rattle on WasmEdge.\n", name.trim()))
}

fn reversed(body: &str) -> String {
    let mut out = String::new();
    for line in body.lines() {
        out.extend(line.chars().rev());
        out.push('\n');
    }
    out
}

fn counts(body: &str) -> Answer {
    json(format!(
        "{{\"lines\":{},\"words\":{},\"characters\":{},\"bytes\":{}}}\n",
        body.lines().count(),
        body.split_whitespace().count(),
        body.chars().count(),
        body.len()
    ))
}

/// The ten most frequent words, the most frequent first.
fn words(body: &str) -> Answer {
    let mut found: BTreeMap<String, usize> = BTreeMap::new();
    for word in body.split(|it: char| !it.is_alphanumeric()) {
        if !word.is_empty() {
            *found.entry(word.to_lowercase()).or_insert(0) += 1;
        }
    }
    let mut list: Vec<(String, usize)> = found.into_iter().collect();
    list.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    let mut out = String::from("[");
    for (index, (word, count)) in list.iter().take(10).enumerate() {
        if index > 0 {
            out.push(',');
        }
        out.push_str(&format!("{{\"word\":{},\"count\":{count}}}", quoted(word)));
    }
    out.push_str("]\n");
    json(out)
}

fn route(method: &str, path: &str, query: &str, body: &str) -> Answer {
    match (method, path) {
        ("GET", "/hello") => hello(query),
        ("POST", "/upper") => text(200, body.to_uppercase()),
        ("POST", "/reverse") => text(200, reversed(body)),
        ("POST", "/count") => counts(body),
        ("POST", "/words") => words(body),
        (_, "/hello" | "/upper" | "/reverse" | "/count" | "/words") => {
            text(405, format!("{method} isn't allowed on {path}\n"))
        }
        _ => text(404, format!("the Rattle handler has no route {path}\n")),
    }
}

fn main() -> u8 {
    let words: Vec<String> = env::args().skip(1).collect();
    if words.len() < 2 {
        eprintln!("usage: api METHOD PATH [QUERY] < BODY");
        return 2;
    }
    let query = words.get(2).map(|it| it.as_str()).unwrap_or("");
    let mut bytes = Vec::new();
    if let Err(error) = io::stdin().take(MOST_BYTES as u64 + 1).read_to_end(&mut bytes) {
        eprintln!("the body can't be read: {error}");
        return 1;
    }
    let answer = if bytes.len() > MOST_BYTES {
        text(413, format!("a body has at most {MOST_BYTES} bytes\n"))
    } else {
        route(&words[0], &words[1], query, &String::from_utf8_lossy(&bytes))
    };
    let written = format!("{}\n{}\n{}", answer.status, answer.kind, answer.body);
    match io::stdout().write_all(written.as_bytes()) {
        Ok(()) => 0,
        Err(_) => 1,
    }
}
