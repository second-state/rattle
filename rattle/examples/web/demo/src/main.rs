// SPDX-License-Identifier: Apache-2.0

//! A demonstration of `web`: a few pages, a small JSON API that keeps notes in memory, and a
//! folder of files.
//!
//! ```sh
//! wasmedge --dir .:. web_demo.wasm 8080 public
//! ```

use std::cell::RefCell;
use std::env;
use std::io::{self, Write};
use std::net::TcpListener;
use std::rc::Rc;
use web::{Request, Response, Router, get, json, post};

struct Note {
    id: u64,
    text: String,
}

struct Notes {
    next: u64,
    kept: Vec<Note>,
}

type Shared = Rc<RefCell<Notes>>;

fn note_json(note: &Note) -> String {
    json::object(&[("id", note.id.to_string()), ("text", json::string(&note.text))])
}

fn hello(request: &Request) -> Response {
    let name = request.param("name").unwrap_or("you");
    let greeting = request.query("greeting").unwrap_or("Hello");
    Response::text(format!("{greeting}, {name}!\n"))
}

fn echo(request: &Request) -> Response {
    let kind = request.header("content-type").unwrap_or("application/octet-stream");
    Response::bytes(kind, request.body.clone())
}

fn search(request: &Request) -> Response {
    match request.query("q") {
        Some(words) => Response::json(json::object(&[
            ("query", json::string(words)),
            ("words", words.split_whitespace().count().to_string()),
        ])),
        None => Response::text("give a query, as in /search?q=some+words\n").status(400),
    }
}

fn sign_up(request: &Request) -> Response {
    let form = request.form();
    let field = |name: &str| form.iter().find(|(key, _)| key == name).map(|(_, value)| value.as_str());
    match (field("name"), field("email")) {
        (Some(name), Some(email)) if !name.is_empty() => {
            Response::html(format!("<p>Welcome, {}. We will write to {}.</p>\n", escape(name), escape(email)))
        }
        _ => Response::text("the form needs a name and an email\n").status(400),
    }
}

/// A text that is safe between two tags.
fn escape(text: &str) -> String {
    text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

fn id_of(request: &Request) -> Option<u64> {
    request.param("id")?.parse().ok()
}

fn app(notes: Shared) -> Router {
    let (list, create, show, remove) = (notes.clone(), notes.clone(), notes.clone(), notes);
    Router::new()
        .route("/hello", get(hello))
        .route("/hello/:name", get(hello))
        .route("/echo", post(echo))
        .route("/search", get(search))
        .route("/signup", post(sign_up))
        .route("/old-home", get(|_| Response::redirect("/")))
        .route("/guide/*page", get(|request: &Request| {
            Response::text(format!("the page `{}` of the guide\n", request.param("page").unwrap_or("")))
        }))
        .route("/guide/latest", get(|_| Response::text("the latest guide\n")))
        .route("/admin/stats", get(|_| Response::json(json::object(&[("secret", String::from("42"))]))))
        .route(
            "/api/notes",
            get(move |_| {
                let items: Vec<String> = list.borrow().kept.iter().map(note_json).collect();
                Response::json(json::array(&items))
            })
            .post(move |request: &Request| {
                let text = request.text();
                if text.trim().is_empty() {
                    return Response::text("a note needs a text\n").status(400);
                }
                let mut notes = create.borrow_mut();
                notes.next += 1;
                let note = Note { id: notes.next, text };
                let body = note_json(&note);
                let place = format!("/api/notes/{}", note.id);
                notes.kept.push(note);
                Response::json(body).status(201).header("Location", &place)
            }),
        )
        .route(
            "/api/notes/:id",
            get(move |request: &Request| {
                let Some(id) = id_of(request) else {
                    return Response::text("a note's id is a number\n").status(400);
                };
                match show.borrow().kept.iter().find(|note| note.id == id) {
                    Some(note) => Response::json(note_json(note)),
                    None => Response::not_found(),
                }
            })
            .delete(move |request: &Request| {
                let Some(id) = id_of(request) else {
                    return Response::text("a note's id is a number\n").status(400);
                };
                let mut notes = remove.borrow_mut();
                let before = notes.kept.len();
                notes.kept.retain(|note| note.id != id);
                if notes.kept.len() < before { Response::new(204) } else { Response::not_found() }
            }),
        )
        .before(|request: &Request| {
            // Everything below /admin needs the token. The first part is compared whole, as a route's is.
            let is_guarded = request.segments().first().is_some_and(|part| *part == "admin");
            if is_guarded && request.header("x-token") != Some("letmein") {
                return Some(Response::text("this needs a token\n").status(401));
            }
            None
        })
        .after(|request: &Request, response: Response| {
            println!("{} {} -> {}", request.method.as_str(), request.path, response.status);
            response.header("Server", "rattle-web")
        })
        .body_limit(64 << 10)
        .read_timeout(2)
}

fn main() -> io::Result<()> {
    let port = env::args().nth(1).and_then(|it| it.parse().ok()).unwrap_or(8080u16);
    let folder = env::args().nth(2).unwrap_or(String::from("public"));
    let notes = Rc::new(RefCell::new(Notes { next: 0, kept: Vec::new() }));
    let app = app(notes)
        .files("/", &folder)
        .fallback(|request: &Request| {
            Response::html(format!("<h1>Nothing at {}</h1>\n", escape(&request.path))).status(404)
        });
    let listener = TcpListener::bind(("0.0.0.0", port))?;
    println!("listening on port {port}, with the files of {folder}");
    io::stdout().flush()?;
    web::serve(listener, &app)
}
