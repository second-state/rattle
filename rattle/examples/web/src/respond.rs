// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! What a handler gives back.

/// A response: a status, headers and a body. The functions that make one set its `Content-Type`,
/// and `Content-Length` is added when it is sent.
pub struct Response {
    pub status: u16,
    pub body: Vec<u8>,
    headers: Vec<(String, String)>,
}

impl Response {
    /// An empty response with that status.
    pub fn new(status: u16) -> Response {
        Response { status, body: Vec::new(), headers: Vec::new() }
    }

    /// A body of that type, with the status 200.
    pub fn bytes(kind: &str, body: Vec<u8>) -> Response {
        Response { status: 200, body, headers: vec![(String::from("Content-Type"), String::from(kind))] }
    }

    pub fn text(body: impl Into<String>) -> Response {
        Response::bytes("text/plain; charset=utf-8", body.into().into_bytes())
    }

    pub fn html(body: impl Into<String>) -> Response {
        Response::bytes("text/html; charset=utf-8", body.into().into_bytes())
    }

    /// A body that is already JSON, as `json::object` writes it.
    pub fn json(body: impl Into<String>) -> Response {
        Response::bytes("application/json", body.into().into_bytes())
    }

    /// Sends the client to another address, with the status 303.
    pub fn redirect(to: &str) -> Response {
        Response::new(303).header("Location", to)
    }

    pub fn not_found() -> Response {
        Response::text("not found\n").status(404)
    }

    pub fn status(mut self, status: u16) -> Response {
        self.status = status;
        self
    }

    /// Sets a header. One of that name, in any case, is replaced.
    pub fn header(mut self, name: &str, value: &str) -> Response {
        self.headers.retain(|(key, _)| !key.eq_ignore_ascii_case(name));
        self.headers.push((String::from(name), String::from(value)));
        self
    }

    pub fn header_value(&self, name: &str) -> Option<&str> {
        for (key, value) in &self.headers {
            if key.eq_ignore_ascii_case(name) {
                return Some(value.as_str());
            }
        }
        None
    }

    /// The bytes to send. An answer to `HEAD` has the headers of the whole response and no body.
    pub fn to_bytes(&self, is_head: bool) -> Vec<u8> {
        let mut head = format!("HTTP/1.1 {} {}\r\n", self.status, reason(self.status));
        for (name, value) in &self.headers {
            // A line break in a value would start a header that the handler didn't write.
            if name.eq_ignore_ascii_case("content-length") || name.eq_ignore_ascii_case("connection") {
                continue;
            }
            let value: String = value.chars().filter(|it| *it != '\r' && *it != '\n').collect();
            head.push_str(&format!("{name}: {value}\r\n"));
        }
        head.push_str(&format!("Content-Length: {}\r\nConnection: close\r\n\r\n", self.body.len()));
        let mut bytes = head.into_bytes();
        if !is_head {
            bytes.extend_from_slice(&self.body);
        }
        bytes
    }
}

/// The words that go with a status.
pub fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        201 => "Created",
        204 => "No Content",
        301 => "Moved Permanently",
        302 => "Found",
        303 => "See Other",
        304 => "Not Modified",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        408 => "Request Timeout",
        413 => "Content Too Large",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        501 => "Not Implemented",
        505 => "HTTP Version Not Supported",
        _ => "Status",
    }
}

/// The type of a file, by the end of its name.
pub fn content_type(name: &str) -> &'static str {
    let extension = match name.rsplit_once('.') {
        Some((_, extension)) => extension.to_ascii_lowercase(),
        None => String::new(),
    };
    match extension.as_str() {
        "html" | "htm" => "text/html; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "json" => "application/json",
        "txt" | "md" => "text/plain; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "ico" => "image/x-icon",
        "wasm" => "application/wasm",
        "pdf" => "application/pdf",
        _ => "application/octet-stream",
    }
}
