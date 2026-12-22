// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! A small HTTP framework: a `Router` maps paths to functions and to folders of files, and `serve`
//! answers requests with it over `std::net`. It needs only the standard library, so it runs on
//! Linux and, compiled to WebAssembly, in WasmEdge.
//!
//! ```
//! let app = Router::new()
//!     .route("/", get(|_| Response::html("<h1>Hello</h1>")))
//!     .route("/users/:id", get(show_user).delete(remove_user))
//!     .files("/static", "public");
//! web::serve(TcpListener::bind(("0.0.0.0", 8080))?, &app)
//! ```
//!
//! A request is answered by the route whose pattern matches its path, then by a folder that
//! `files` mounted, and then by the fallback. One connection is answered at a time.

mod parse;
mod respond;
mod router;

pub mod json;

pub use parse::{Method, Request, decode, pairs};
pub use respond::{Response, content_type, reason};
pub use router::{MethodRouter, Router, any, delete, get, patch, post, put};

use std::io::{self, Write};
use std::net::{TcpListener, TcpStream};
use std::time::Duration;

/// Answers every connection of the listener with the router, one at a time. It returns only if
/// the listener fails.
pub fn serve(listener: TcpListener, router: &Router) -> io::Result<()> {
    for stream in listener.incoming() {
        // A connection that fails is the client's loss, and the next one is still answered.
        let _ = stream.and_then(|stream| answer(stream, router));
    }
    Ok(())
}

/// Answers the one request of a connection.
pub fn answer(mut stream: TcpStream, router: &Router) -> io::Result<()> {
    // A client that stops sending would otherwise keep every other one waiting.
    let _ = stream.set_read_timeout(Some(Duration::from_secs(router.most_wait())));
    let (response, is_head) = match parse::read(&stream, router.most_body()) {
        Ok(Some(request)) => {
            let is_head = request.method == Method::Head;
            (router.handle(request), is_head)
        }
        // The client closed the connection and asked for nothing.
        Ok(None) => return Ok(()),
        Err(refusal) => (Response::text(refusal.text).status(refusal.status), false),
    };
    stream.write_all(&response.to_bytes(is_head))?;
    stream.flush()
}
