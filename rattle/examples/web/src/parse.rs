// SPDX-License-Identifier: Apache-2.0

//! Reading a request from a connection.

use std::io::{self, BufRead, BufReader, ErrorKind, Read};
use std::net::TcpStream;

/// The most bytes that a request's first line and its headers may take together.
const MOST_HEAD: usize = 16 << 10;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Method {
    Get,
    Head,
    Post,
    Put,
    Patch,
    Delete,
    Options,
}

impl Method {
    pub fn parse(word: &str) -> Option<Method> {
        match word {
            "GET" => Some(Method::Get),
            "HEAD" => Some(Method::Head),
            "POST" => Some(Method::Post),
            "PUT" => Some(Method::Put),
            "PATCH" => Some(Method::Patch),
            "DELETE" => Some(Method::Delete),
            "OPTIONS" => Some(Method::Options),
            _ => None,
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Method::Get => "GET",
            Method::Head => "HEAD",
            Method::Post => "POST",
            Method::Put => "PUT",
            Method::Patch => "PATCH",
            Method::Delete => "DELETE",
            Method::Options => "OPTIONS",
        }
    }
}

/// A request. The path is decoded, and so are the names and values of the query. A `Router` takes the
/// empty parts out of the path before any function sees it.
pub struct Request {
    pub method: Method,
    pub path: String,
    /// The query as it was sent, without its `?`.
    pub raw_query: String,
    pub body: Vec<u8>,
    query: Vec<(String, String)>,
    /// The names are in lower case.
    headers: Vec<(String, String)>,
    params: Vec<(String, String)>,
}

fn find<'a>(pairs: &'a [(String, String)], name: &str) -> Option<&'a str> {
    for (key, value) in pairs {
        if key == name {
            return Some(value.as_str());
        }
    }
    None
}

impl Request {
    /// The parts of the path between its slashes: `admin` and `stats` for `/admin/stats`.
    pub fn segments(&self) -> Vec<&str> {
        self.path.split('/').filter(|part| !part.is_empty()).collect()
    }

    /// A request that no connection sent, for a test or for a call of `Router::handle`. The target
    /// is a path that may have a query.
    pub fn new(method: Method, target: &str) -> Request {
        let (path, raw_query) = target.split_once('?').unwrap_or((target, ""));
        Request {
            method,
            path: decode(path, false),
            raw_query: String::from(raw_query),
            body: Vec::new(),
            query: pairs(raw_query),
            headers: Vec::new(),
            params: Vec::new(),
        }
    }

    pub fn with_body(mut self, body: &[u8]) -> Request {
        self.body = body.to_vec();
        self
    }

    pub fn with_header(mut self, name: &str, value: &str) -> Request {
        self.headers.push((name.to_ascii_lowercase(), String::from(value)));
        self
    }

    /// What a `:name` or a `*name` of the route's pattern matched.
    pub fn param(&self, name: &str) -> Option<&str> {
        find(&self.params, name)
    }

    /// The first value of that name in the query.
    pub fn query(&self, name: &str) -> Option<&str> {
        find(&self.query, name)
    }

    /// A header's value. The name's case doesn't matter.
    pub fn header(&self, name: &str) -> Option<&str> {
        find(&self.headers, &name.to_ascii_lowercase())
    }

    /// The body as text. Bytes that aren't UTF-8 become U+FFFD.
    pub fn text(&self) -> String {
        String::from_utf8_lossy(&self.body).into_owned()
    }

    /// The names and values of a body that a form sent, as `a=1&b=two+words`.
    pub fn form(&self) -> Vec<(String, String)> {
        pairs(&self.text())
    }

    pub(crate) fn set_params(&mut self, params: Vec<(String, String)>) {
        self.params = params;
    }
}

/// The text that `%41` and the like stand for. A `+` is a space if `plus_is_space`, as in a query.
/// A `%` that two hexadecimal digits don't follow stays as it is.
pub fn decode(text: &str, plus_is_space: bool) -> String {
    let bytes = text.as_bytes();
    let mut decoded = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        let byte = bytes[index];
        if byte == b'%' && index + 2 < bytes.len() && digit(bytes[index + 1]).is_some() && digit(bytes[index + 2]).is_some() {
            decoded.push(digit(bytes[index + 1]).unwrap_or(0) * 16 + digit(bytes[index + 2]).unwrap_or(0));
            index += 3;
        } else {
            decoded.push(if byte == b'+' && plus_is_space { b' ' } else { byte });
            index += 1;
        }
    }
    String::from_utf8_lossy(&decoded).into_owned()
}

fn digit(byte: u8) -> Option<u8> {
    match byte {
        b'0'..=b'9' => Some(byte - b'0'),
        b'a'..=b'f' => Some(byte - b'a' + 10),
        b'A'..=b'F' => Some(byte - b'A' + 10),
        _ => None,
    }
}

/// The decoded names and values of `a=1&b=two+words`. A name with no `=` has an empty value.
pub fn pairs(text: &str) -> Vec<(String, String)> {
    let mut found = Vec::new();
    for pair in text.split('&') {
        if pair.is_empty() {
            continue;
        }
        let (name, value) = pair.split_once('=').unwrap_or((pair, ""));
        found.push((decode(name, true), decode(value, true)));
    }
    found
}

/// Why a request isn't answered by the router: the status to send, and a line for the client.
pub struct Refusal {
    pub status: u16,
    pub text: &'static str,
}

fn refuse(status: u16, text: &'static str) -> io::Result<Result<Option<Request>, Refusal>> {
    Ok(Err(Refusal { status, text }))
}

/// Reads one line, without its end, and counts its bytes against what the head may still take.
/// `None` is for a line that is too long or that the connection cut short.
fn read_line(reader: &mut BufReader<&TcpStream>, left: &mut usize) -> io::Result<Option<String>> {
    let mut line = Vec::new();
    let read = reader.take(*left as u64 + 1).read_until(b'\n', &mut line)?;
    if read > *left || line.last() != Some(&b'\n') {
        return Ok(None);
    }
    *left -= read;
    line.pop();
    if line.last() == Some(&b'\r') {
        line.pop();
    }
    Ok(Some(String::from_utf8_lossy(&line).into_owned()))
}

/// Reads a request. `Ok(None)` is for a connection that closed before it sent anything.
pub fn read(stream: &TcpStream, most_body: usize) -> Result<Option<Request>, Refusal> {
    match read_or_refuse(stream, most_body) {
        Ok(Ok(request)) => Ok(request),
        Ok(Err(refusal)) => Err(refusal),
        Err(error) if matches!(error.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => {
            Err(Refusal { status: 408, text: "the request took too long to arrive\n" })
        }
        // A connection that fails as it is read has nothing to answer.
        Err(_) => Ok(None),
    }
}

fn read_or_refuse(stream: &TcpStream, most_body: usize) -> io::Result<Result<Option<Request>, Refusal>> {
    let mut reader = BufReader::new(stream);
    let mut left = MOST_HEAD;
    if reader.fill_buf()?.is_empty() {
        return Ok(Ok(None));
    }
    let Some(line) = read_line(&mut reader, &mut left)? else {
        return refuse(431, "the request's head is too large\n");
    };
    let mut words = line.split(' ');
    let (Some(method), Some(target), Some(version), None) = (words.next(), words.next(), words.next(), words.next()) else {
        return refuse(400, "the request's first line is malformed\n");
    };
    if version != "HTTP/1.1" && version != "HTTP/1.0" {
        return refuse(505, "only HTTP/1.0 and HTTP/1.1 are answered\n");
    }
    let Some(method) = Method::parse(method) else {
        return refuse(501, "the method isn't one that this server knows\n");
    };
    if !target.starts_with('/') {
        return refuse(400, "the request's target has to be a path\n");
    }
    let mut request = Request::new(method, target);
    let mut length = 0;
    loop {
        let Some(header) = read_line(&mut reader, &mut left)? else {
            return refuse(431, "the request's head is too large\n");
        };
        if header.is_empty() {
            break;
        }
        let Some((name, value)) = header.split_once(':') else {
            return refuse(400, "a header has no colon\n");
        };
        let (name, value) = (name.trim().to_ascii_lowercase(), value.trim());
        if name == "content-length" {
            let Ok(count) = value.parse::<usize>() else {
                return refuse(400, "the Content-Length isn't a number\n");
            };
            length = count;
        }
        if name == "transfer-encoding" {
            return refuse(501, "a body has to come with its Content-Length\n");
        }
        request.headers.push((name, String::from(value)));
    }
    if length > most_body {
        return refuse(413, "the request's body is too large\n");
    }
    let mut body = vec![0; length];
    if let Err(error) = reader.read_exact(&mut body) {
        if error.kind() != ErrorKind::UnexpectedEof {
            return Err(error);
        }
        return refuse(400, "the body is shorter than its Content-Length\n");
    }
    request.body = body;
    Ok(Ok(Some(request)))
}
