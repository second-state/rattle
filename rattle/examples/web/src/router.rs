// SPDX-License-Identifier: Apache-2.0

//! Mapping a request to the function or the file that answers it.

use crate::parse::{Method, Request};
use crate::respond::{Response, content_type};
use std::fs;

/// A function that answers a request. A closure may hold what it needs.
pub type Handler = Box<dyn Fn(&Request) -> Response>;

/// The handlers of one path, by method. `get(list).post(create)` makes one.
pub struct MethodRouter {
    handlers: Vec<(Method, Handler)>,
    any: Option<Handler>,
}

impl MethodRouter {
    fn new() -> MethodRouter {
        MethodRouter { handlers: Vec::new(), any: None }
    }

    /// Answers that method with the handler. A later handler for the same method replaces it.
    pub fn on<F: Fn(&Request) -> Response + 'static>(mut self, method: Method, handler: F) -> MethodRouter {
        self.handlers.retain(|(it, _)| *it != method);
        self.handlers.push((method, Box::new(handler)));
        self
    }

    pub fn get<F: Fn(&Request) -> Response + 'static>(self, handler: F) -> MethodRouter {
        self.on(Method::Get, handler)
    }

    pub fn post<F: Fn(&Request) -> Response + 'static>(self, handler: F) -> MethodRouter {
        self.on(Method::Post, handler)
    }

    pub fn put<F: Fn(&Request) -> Response + 'static>(self, handler: F) -> MethodRouter {
        self.on(Method::Put, handler)
    }

    pub fn patch<F: Fn(&Request) -> Response + 'static>(self, handler: F) -> MethodRouter {
        self.on(Method::Patch, handler)
    }

    pub fn delete<F: Fn(&Request) -> Response + 'static>(self, handler: F) -> MethodRouter {
        self.on(Method::Delete, handler)
    }

    /// Answers every method that has no handler of its own.
    pub fn any<F: Fn(&Request) -> Response + 'static>(mut self, handler: F) -> MethodRouter {
        self.any = Some(Box::new(handler));
        self
    }

    /// The handler for a method. `HEAD` is answered as `GET` is, and its body isn't sent.
    fn find(&self, method: Method) -> Option<&Handler> {
        for (it, handler) in &self.handlers {
            if *it == method {
                return Some(handler);
            }
        }
        if method == Method::Head {
            for (it, handler) in &self.handlers {
                if *it == Method::Get {
                    return Some(handler);
                }
            }
        }
        self.any.as_ref()
    }

    /// The methods to name in `Allow`.
    fn allowed(&self) -> String {
        let mut names: Vec<&str> = self.handlers.iter().map(|(method, _)| method.as_str()).collect();
        if names.contains(&"GET") && !names.contains(&"HEAD") {
            names.push("HEAD");
        }
        names.join(", ")
    }
}

pub fn get<F: Fn(&Request) -> Response + 'static>(handler: F) -> MethodRouter {
    MethodRouter::new().get(handler)
}

pub fn post<F: Fn(&Request) -> Response + 'static>(handler: F) -> MethodRouter {
    MethodRouter::new().post(handler)
}

pub fn put<F: Fn(&Request) -> Response + 'static>(handler: F) -> MethodRouter {
    MethodRouter::new().put(handler)
}

pub fn patch<F: Fn(&Request) -> Response + 'static>(handler: F) -> MethodRouter {
    MethodRouter::new().patch(handler)
}

pub fn delete<F: Fn(&Request) -> Response + 'static>(handler: F) -> MethodRouter {
    MethodRouter::new().delete(handler)
}

pub fn any<F: Fn(&Request) -> Response + 'static>(handler: F) -> MethodRouter {
    MethodRouter::new().any(handler)
}

/// One part of a pattern, between two slashes.
enum Segment {
    /// The same text in the path.
    Literal(String),
    /// `:name`: any one part, which isn't empty.
    Param(String),
    /// `*name`: the rest of the path, which may be empty and may have slashes.
    Rest(String),
}

struct Route {
    segments: Vec<Segment>,
    methods: MethodRouter,
}

/// The parts of a path. `/a/b`, `a/b` and `/a/b/` have the same two.
fn parts(path: &str) -> Vec<&str> {
    path.split('/').filter(|part| !part.is_empty()).collect()
}

impl Route {
    fn new(pattern: &str, methods: MethodRouter) -> Route {
        let mut segments = Vec::new();
        for part in parts(pattern) {
            if let Some(Segment::Rest(_)) = segments.last() {
                panic!("in the route `{pattern}`, a `*` part has to be the last");
            }
            segments.push(match (part.strip_prefix(':'), part.strip_prefix('*')) {
                (Some(name), _) => Segment::Param(String::from(name)),
                (_, Some(name)) => Segment::Rest(String::from(name)),
                _ => Segment::Literal(String::from(part)),
            });
        }
        Route { segments, methods }
    }

    /// What the pattern's names stand for in this path, and how many parts matched a literal. A
    /// route with more of those is the closer match.
    fn matched(&self, path: &[&str]) -> Option<(Vec<(String, String)>, usize)> {
        let (mut params, mut literals) = (Vec::new(), 0);
        for (index, segment) in self.segments.iter().enumerate() {
            match segment {
                Segment::Rest(name) => {
                    let rest = if index < path.len() { path[index..].join("/") } else { String::new() };
                    params.push((name.clone(), rest));
                    return Some((params, literals));
                }
                Segment::Literal(text) => {
                    if index >= path.len() || path[index] != text.as_str() {
                        return None;
                    }
                    literals += 1;
                }
                Segment::Param(name) => {
                    if index >= path.len() {
                        return None;
                    }
                    params.push((name.clone(), String::from(path[index])));
                }
            }
        }
        if path.len() == self.segments.len() { Some((params, literals)) } else { None }
    }
}

struct Mount {
    prefix: Vec<String>,
    folder: String,
}

/// What may answer a request before its route does, and what may change the answer afterwards.
type Before = Box<dyn Fn(&Request) -> Option<Response>>;
type After = Box<dyn Fn(&Request, Response) -> Response>;

/// The routes of an application.
pub struct Router {
    routes: Vec<Route>,
    mounts: Vec<Mount>,
    fallback: Option<Handler>,
    before: Vec<Before>,
    after: Vec<After>,
    most_body: usize,
    most_wait: u64,
}

impl Router {
    pub fn new() -> Router {
        Router { routes: Vec::new(), mounts: Vec::new(), fallback: None, before: Vec::new(), after: Vec::new(), most_body: 1 << 20, most_wait: 10 }
    }

    /// Answers the paths that match a pattern. In `/users/:id/files/*path`, `:id` is any one part
    /// and `*path` is all the rest. `Request::param` gives what each matched. Of two patterns that
    /// match a path, the one with more literal parts answers, and then the one that was added first.
    pub fn route(mut self, pattern: &str, methods: MethodRouter) -> Router {
        self.routes.push(Route::new(pattern, methods));
        self
    }

    /// Answers `GET` and `HEAD` below a prefix with the files of a folder: with `/static` and
    /// `public`, `/static/css/site.css` is the file `public/css/site.css`. A folder is answered
    /// with its `index.html`. A route that matches the path answers first.
    ///
    /// No path leads out of the folder: one that `web_paths::is_safe` refuses is not found.
    pub fn files(mut self, prefix: &str, folder: &str) -> Router {
        let prefix = parts(prefix).into_iter().map(String::from).collect();
        self.mounts.push(Mount { prefix, folder: String::from(folder.trim_end_matches('/')) });
        self
    }

    /// Answers what no route and no file does. Without one, that is a plain 404.
    pub fn fallback<F: Fn(&Request) -> Response + 'static>(mut self, handler: F) -> Router {
        self.fallback = Some(Box::new(handler));
        self
    }

    /// Runs before a request is routed. If it gives a response, that is the answer, and neither a
    /// later `before` nor a handler runs. The `after` functions still do.
    pub fn before<F: Fn(&Request) -> Option<Response> + 'static>(mut self, check: F) -> Router {
        self.before.push(Box::new(check));
        self
    }

    /// Runs on every answer, in the order added, and gives the answer to send.
    pub fn after<F: Fn(&Request, Response) -> Response + 'static>(mut self, change: F) -> Router {
        self.after.push(Box::new(change));
        self
    }

    /// The most bytes that a request's body may have. A longer one gets the status 413.
    pub fn body_limit(mut self, bytes: usize) -> Router {
        self.most_body = bytes;
        self
    }

    /// The most seconds to wait for more of a request, which is 10 at first. A client that takes
    /// longer gets the status 408.
    pub fn read_timeout(mut self, seconds: u64) -> Router {
        self.most_wait = seconds;
        self
    }

    pub fn most_wait(&self) -> u64 {
        self.most_wait
    }

    pub fn most_body(&self) -> usize {
        self.most_body
    }

    /// The answer to a request. This reads no connection, so a test can call it.
    ///
    /// The path loses its empty parts first, so `//admin//stats/` is `/admin/stats` for the `before` and
    /// `after` functions as it is for the routes. A check of the path can't then be passed by another
    /// spelling of it.
    pub fn handle(&self, mut request: Request) -> Response {
        let path = format!("/{}", parts(&request.path).join("/"));
        request.path = path;
        let mut response = None;
        for check in &self.before {
            response = check(&request);
            if response.is_some() {
                break;
            }
        }
        let mut response = match response {
            Some(response) => response,
            None => self.dispatch(&mut request),
        };
        for change in &self.after {
            response = change(&request, response);
        }
        response
    }

    fn dispatch(&self, request: &mut Request) -> Response {
        let path = request.path.clone();
        let path = parts(&path);
        // The closest route that has a handler for the method. One that matches the path alone
        // still decides what `Allow` names.
        let mut best: Option<(&Handler, Vec<(String, String)>, usize)> = None;
        let mut allowed: Option<String> = None;
        for route in &self.routes {
            let Some((params, literals)) = route.matched(&path) else {
                continue;
            };
            match route.methods.find(request.method) {
                Some(handler) => {
                    if best.as_ref().is_none_or(|(_, _, most)| literals > *most) {
                        best = Some((handler, params, literals));
                    }
                }
                None => {
                    if allowed.is_none() {
                        allowed = Some(route.methods.allowed());
                    }
                }
            }
        }
        if let Some((handler, params, _)) = best {
            request.set_params(params);
            return handler(request);
        }
        if let Some(allowed) = allowed {
            return Response::text("method not allowed\n").status(405).header("Allow", &allowed);
        }
        if let Some(response) = self.file(request.method, &path) {
            return response;
        }
        match &self.fallback {
            Some(handler) => handler(request),
            None => Response::not_found(),
        }
    }

    /// The file that a path names below the mount with the longest prefix of it.
    fn file(&self, method: Method, path: &[&str]) -> Option<Response> {
        let mut best: Option<&Mount> = None;
        for mount in &self.mounts {
            let covers = mount.prefix.len() <= path.len() && mount.prefix.iter().zip(path).all(|(a, b)| a.as_str() == *b);
            if covers && best.is_none_or(|it| mount.prefix.len() > it.prefix.len()) {
                best = Some(mount);
            }
        }
        let mount = best?;
        if method != Method::Get && method != Method::Head {
            return Some(Response::text("method not allowed\n").status(405).header("Allow", "GET, HEAD"));
        }
        let rest = path[mount.prefix.len()..].join("/");
        if !web_paths::is_safe(rest.as_bytes()) {
            return None;
        }
        let mut name = if rest.is_empty() { mount.folder.clone() } else { format!("{}/{rest}", mount.folder) };
        if fs::metadata(&name).ok()?.is_dir() {
            name.push_str("/index.html");
        }
        let bytes = fs::read(&name).ok()?;
        Some(Response::bytes(content_type(&name), bytes))
    }
}
