// SPDX-License-Identifier: Apache-2.0

//! An axum server whose request handlers are Rattle functions.
//!
//! axum maps each route to one Rattle function. Each function is a program of its own under `handlers/`,
//! which the Rattle compiler wrote as a WebAssembly module, and a route runs its module. WasmEdge is linked
//! into this executable, and so are the modules. Each call gets a fresh instance, with its own memory,
//! arguments and standard streams, and no directory or socket of the host.
//!
//! | Route | Module | Rattle function |
//! |---|---|---|
//! | `GET /fib/{index}` | `fib.wasm` | `fibonacci(index)` |
//! | `POST /upper` | `upper.wasm` | `upper(body)` |
//! | `POST /reverse` | `reverse.wasm` | `reversed(body)` |
//! | `POST /lines` | `lines.wasm` | `count(body, b'\n')` |

use std::collections::HashMap;
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::sync::{Arc, OnceLock};
use std::thread;

use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{header, StatusCode};
use axum::response::{Html, IntoResponse, Response};
use axum::routing::{get, post};
use axum::Router;
use tokio::sync::Semaphore;
use wasmedge_sdk::vm::SyncInst;
use wasmedge_sdk::wasi::WasiModule;
use wasmedge_sdk::{params, LogManager, Module, Store, Vm};

/// A Rattle handler: the module that the first step of the README compiled from `handlers/NAME/src/main.rt`,
/// and what is left of reading and validating it, which happens once.
struct Handler {
    name: &'static str,
    bytes: &'static [u8],
    module: OnceLock<Module>,
}

macro_rules! handler {
    ($name:literal) => {
        Handler { name: $name, bytes: include_bytes!(concat!("../", $name, ".wasm")), module: OnceLock::new() }
    };
}

static FIB: Handler = handler!("fib");
static UPPER: Handler = handler!("upper");
static REVERSE: Handler = handler!("reverse");
static LINES: Handler = handler!("lines");

/// The most bytes of a request's body.
const MOST_BYTES: usize = 64 * 1024;
/// The most bytes of a module's output that are kept. It may write more, which is read and dropped.
const MOST_OUTPUT: usize = 1024 * 1024;
/// How many modules run at once. Each one keeps a thread until its `main` returns.
const MOST_GUESTS: usize = 8;

/// What a module's run left: the status of its `main`, and what it wrote.
struct Finished {
    status: u32,
    output: Vec<u8>,
    errors: Vec<u8>,
}

impl Handler {
    /// The module. Each request makes its own instance of it.
    fn module(&self) -> Result<Module, String> {
        if let Some(module) = self.module.get() {
            return Ok(module.clone());
        }
        let module = Module::from_bytes(None, self.bytes)
            .map_err(|error| format!("{}.wasm is invalid: {error}", self.name))?;
        Ok(self.module.get_or_init(|| module).clone())
    }
}

/// Reads a pipe to its end, and keeps its first bytes.
fn drain(mut pipe: impl Read) -> Vec<u8> {
    let mut kept = Vec::new();
    let mut buffer = [0; 8192];
    loop {
        match pipe.read(&mut buffer) {
            Ok(0) | Err(_) => return kept,
            Ok(count) => {
                let room = MOST_OUTPUT - kept.len();
                kept.extend_from_slice(&buffer[..count.min(room)]);
            }
        }
    }
}

/// Runs a Rattle program's `main` in a new instance, as `wasmedge MODULE ARGUMENT..` does, with `input` as
/// its standard input. The first argument is the program's name, and none may hold a NUL byte.
fn run(module: Module, arguments: &[&str], input: &[u8]) -> Result<Finished, String> {
    let pipe = |name: &str| io::pipe().map_err(|error| format!("no pipe for {name}: {error}"));
    let (input_read, mut input_write) = pipe("the input")?;
    let (output_read, output_write) = pipe("the output")?;
    let (errors_read, errors_write) = pipe("the errors")?;

    thread::scope(|scope| {
        // The pipes are read and written beside the module, so that none of them fills up and blocks it.
        scope.spawn(move || {
            // A program that doesn't read its input closes the pipe, which is no error.
            let _ = input_write.write_all(input);
        });
        let output = scope.spawn(move || drain(output_read));
        let errors = scope.spawn(move || drain(errors_read));

        let status = (|| {
            // SAFETY: The three descriptors stay open until `wasi` is dropped, at the end of this closure.
            let mut wasi = unsafe {
                WasiModule::create_with_fds(
                    Some(arguments.to_vec()),
                    None,
                    None,
                    input_read.as_raw_fd(),
                    output_write.as_raw_fd(),
                    errors_write.as_raw_fd(),
                )
            }
            .map_err(|error| format!("WASI can't start: {error}"))?;
            {
                let mut instances: HashMap<String, &mut dyn SyncInst> = HashMap::new();
                instances.insert(wasi.name().into(), wasi.as_mut());
                let store = Store::new(None, instances).map_err(|error| format!("no store: {error}"))?;
                let mut vm = Vm::new(store);
                vm.register_module(None, module).map_err(|error| format!("the module can't start: {error}"))?;
                // A Rattle program that aborts, as on an overflow in the dialect, is a trap here.
                vm.run_func(None, "_start", params!()).map_err(|error| format!("the module stopped: {error}"))?;
            }
            Ok(wasi.exit_code())
        })();

        // Closing the module's ends lets the two readers finish.
        drop((input_read, output_write, errors_write));
        let output = output.join().unwrap_or_default();
        let errors = errors.join().unwrap_or_default();
        status.map(|status| Finished { status, output, errors })
    })
}

/// The status of a handler whose Rattle function returned a value, and of one whose function returned `None`.
const RETURNED: u32 = 0;
const NOTHING: u32 = 1;

type Guests = State<Arc<Semaphore>>;

fn plain(status: StatusCode, body: impl Into<Vec<u8>>) -> Response {
    (status, [(header::CONTENT_TYPE, "text/plain; charset=utf-8")], body.into()).into_response()
}

/// Runs a handler's module: `NAME ARGUMENT..`, with `text` as the standard input. It runs off the threads
/// that serve connections, and at most `MOST_GUESTS` run at once.
async fn call(
    guests: Arc<Semaphore>,
    handler: &'static Handler,
    arguments: &[String],
    text: Bytes,
) -> Result<Finished, Response> {
    let failed = |message: String| {
        eprintln!("error: {}: {message}", handler.name);
        plain(StatusCode::BAD_GATEWAY, "the Rattle function gave no answer\n")
    };
    let mut words = vec![String::from(handler.name)];
    words.extend_from_slice(arguments);
    let _permit = guests.acquire_owned().await.map_err(|error| failed(error.to_string()))?;
    let task = tokio::task::spawn_blocking(move || {
        let words: Vec<&str> = words.iter().map(String::as_str).collect();
        run(handler.module()?, &words, &text)
    });
    let finished = task.await.map_err(|error| failed(error.to_string()))?.map_err(failed)?;
    match finished.status {
        RETURNED | NOTHING => Ok(finished),
        status => Err(failed(format!("status {status}: {}", String::from_utf8_lossy(&finished.errors)))),
    }
}

/// `GET /fib/{index}` is `fibonacci(index)`. axum refuses an index that is no `u32`.
async fn fib(State(guests): Guests, Path(index): Path<u32>) -> Response {
    match call(guests, &FIB, &[index.to_string()], Bytes::new()).await {
        Ok(Finished { status: NOTHING, .. }) => {
            plain(StatusCode::BAD_REQUEST, format!("fib({index}) doesn't fit in 128 bits\n"))
        }
        Ok(finished) => plain(StatusCode::OK, format!("fib({index}) = {}\n", String::from_utf8_lossy(&finished.output))),
        Err(response) => response,
    }
}

/// `POST /upper` is `upper(body)`.
async fn upper(State(guests): Guests, body: Bytes) -> Response {
    match call(guests, &UPPER, &[], body).await {
        Ok(finished) => plain(StatusCode::OK, finished.output),
        Err(response) => response,
    }
}

/// `POST /reverse` is `reversed(body)`.
async fn reverse(State(guests): Guests, body: Bytes) -> Response {
    match call(guests, &REVERSE, &[], body).await {
        Ok(finished) => plain(StatusCode::OK, finished.output),
        Err(response) => response,
    }
}

/// `POST /lines` is `count(body, b'\n')`.
async fn lines(State(guests): Guests, body: Bytes) -> Response {
    match call(guests, &LINES, &[], body).await {
        Ok(mut finished) => {
            finished.output.push(b'\n');
            plain(StatusCode::OK, finished.output)
        }
        Err(response) => response,
    }
}

async fn stop_signal() {
    let _ = tokio::signal::ctrl_c().await;
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    // WasmEdge otherwise logs each instance that it makes.
    LogManager::log_error_info();
    // A module that doesn't validate should stop the server before it listens.
    for handler in [&FIB, &UPPER, &REVERSE, &LINES] {
        handler.module()?;
    }

    let address = std::env::args().nth(1).unwrap_or_else(|| String::from("127.0.0.1:3000"));
    let app = Router::new()
        .route("/", get(|| async { Html(include_str!("index.html")) }))
        .route("/fib/{index}", get(fib))
        .route("/upper", post(upper))
        .route("/reverse", post(reverse))
        .route("/lines", post(lines))
        .layer(DefaultBodyLimit::max(MOST_BYTES))
        .with_state(Arc::new(Semaphore::new(MOST_GUESTS)));
    let listener = tokio::net::TcpListener::bind(&address).await?;
    println!("listening on http://{}", listener.local_addr()?);
    axum::serve(listener, app).with_graceful_shutdown(stop_signal()).await?;
    Ok(())
}
