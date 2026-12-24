// SPDX-License-Identifier: Apache-2.0

//! An axum server whose requests are answered by Rattle programs.
//!
//! WasmEdge is linked into this executable, and so are the two WebAssembly modules that the Rattle compiler
//! wrote. Each request gets a fresh instance of a module, with its own memory, arguments and standard
//! streams, and no directory or socket of the host.
//!
//! | Route | Module | Source |
//! |---|---|---|
//! | `GET /calc/{command}?q=..` | `wasi_calc.wasm` | `../wasi_calc/src/main.rt`, the proved calculator |
//! | any method on `/api/{route}` | `api.wasm` | `handlers/api.rs`, in Rattle's Rust dialect |

use std::collections::HashMap;
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::sync::{Arc, OnceLock};
use std::thread;

use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, Path, RawQuery, State};
use axum::http::{header, Method, StatusCode};
use axum::response::{Html, IntoResponse, Response};
use axum::routing::{any, get};
use axum::Router;
use tokio::sync::Semaphore;
use wasmedge_sdk::vm::SyncInst;
use wasmedge_sdk::wasi::WasiModule;
use wasmedge_sdk::{params, LogManager, Module, Store, Vm};

/// The modules, as `build-wasm.sh` compiled them from Rattle.
static CALCULATOR: &[u8] = include_bytes!("../wasm/wasi_calc.wasm");
static API: &[u8] = include_bytes!("../wasm/api.wasm");

/// The most bytes of a request's body, which `handlers/api.rs` also checks.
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

/// A module that was read and validated once. Each request makes its own instance of it.
fn module(cell: &'static OnceLock<Module>, bytes: &[u8]) -> Result<Module, String> {
    if let Some(module) = cell.get() {
        return Ok(module.clone());
    }
    let module = Module::from_bytes(None, bytes).map_err(|error| format!("the module is invalid: {error}"))?;
    Ok(cell.get_or_init(|| module).clone())
}

fn calculator() -> Result<Module, String> {
    static CELL: OnceLock<Module> = OnceLock::new();
    module(&CELL, CALCULATOR)
}

fn api() -> Result<Module, String> {
    static CELL: OnceLock<Module> = OnceLock::new();
    module(&CELL, API)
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

/// Runs a module off the threads that serve connections, and at most `MOST_GUESTS` at once.
async fn run_blocking(
    guests: Arc<Semaphore>,
    module: fn() -> Result<Module, String>,
    arguments: Vec<String>,
    input: Bytes,
) -> Result<Finished, Response> {
    let failed = |message: String| {
        eprintln!("error: {message}");
        (StatusCode::INTERNAL_SERVER_ERROR, "the Rattle module failed\n").into_response()
    };
    // An argument reaches WASI as a C string, and a path can hold `%00`.
    if arguments.iter().any(|it| it.contains('\0')) {
        return Err((StatusCode::BAD_REQUEST, "a NUL byte isn't allowed\n").into_response());
    }
    let _permit = guests.acquire_owned().await.map_err(|error| failed(error.to_string()))?;
    let task = tokio::task::spawn_blocking(move || {
        let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
        run(module()?, &arguments, &input)
    });
    task.await.map_err(|error| failed(error.to_string()))?.map_err(failed)
}

fn plain(status: StatusCode, body: Vec<u8>) -> Response {
    (status, [(header::CONTENT_TYPE, "text/plain; charset=utf-8")], body).into_response()
}

/// The value of a query's first field of this name, decoded.
fn field(query: &str, name: &str) -> Option<String> {
    let decode = |text: &str| {
        let bytes = text.as_bytes();
        let hex = |byte: u8| (byte as char).to_digit(16);
        let (mut out, mut at) = (Vec::new(), 0);
        while at < bytes.len() {
            if bytes[at] == b'%' && at + 2 < bytes.len() {
                if let (Some(high), Some(low)) = (hex(bytes[at + 1]), hex(bytes[at + 2])) {
                    out.push((high * 16 + low) as u8);
                    at += 3;
                    continue;
                }
            }
            out.push(if bytes[at] == b'+' { b' ' } else { bytes[at] });
            at += 1;
        }
        String::from_utf8_lossy(&out).into_owned()
    };
    query.split('&').find_map(|pair| {
        let (key, value) = pair.split_once('=').unwrap_or((pair, ""));
        (decode(key) == name).then(|| decode(value))
    })
}

/// `GET /calc/eval?q=2*(3+4)`, `/calc/fib?q=186`, `/calc/primes?q=30` and `/calc/stats?q=3 1.5 8`: the
/// calculator's command line. It prints an answer and returns 0, or prints a reason and returns 2.
async fn calc(
    State(guests): State<Arc<Semaphore>>,
    Path(command): Path<String>,
    RawQuery(query): RawQuery,
) -> Response {
    let words = field(query.as_deref().unwrap_or(""), "q").unwrap_or_default();
    let mut arguments = vec![String::from("calc"), command.clone()];
    if command == "eval" {
        arguments.push(words);
    } else {
        arguments.extend(words.split_whitespace().map(String::from));
    }
    match run_blocking(guests, calculator, arguments, Bytes::new()).await {
        Ok(finished) if finished.status == 0 => plain(StatusCode::OK, finished.output),
        Ok(finished) => plain(StatusCode::BAD_REQUEST, finished.errors),
        Err(response) => response,
    }
}

/// Everything under `/api` goes to the Rattle handler, which routes it and writes the status, the content
/// type and the body.
async fn rattle_api(
    State(guests): State<Arc<Semaphore>>,
    method: Method,
    Path(route): Path<String>,
    RawQuery(query): RawQuery,
    body: Bytes,
) -> Response {
    let arguments = vec![String::from("api"), method.to_string(), format!("/{route}"), query.unwrap_or_default()];
    let finished = match run_blocking(guests, api, arguments, body).await {
        Ok(finished) => finished,
        Err(response) => return response,
    };
    let mut lines = finished.output.splitn(3, |byte| *byte == b'\n');
    let status = lines.next().and_then(|it| std::str::from_utf8(it).ok()).and_then(|it| it.parse::<u16>().ok());
    let kind = lines.next().and_then(|it| std::str::from_utf8(it).ok());
    let (Some(status), Some(kind), 0) = (status.and_then(|it| StatusCode::from_u16(it).ok()), kind, finished.status)
    else {
        eprintln!("error: the handler returned {}: {}", finished.status, String::from_utf8_lossy(&finished.errors));
        return (StatusCode::BAD_GATEWAY, "the Rattle handler gave no answer\n").into_response();
    };
    let body = lines.next().unwrap_or_default().to_vec();
    match header::HeaderValue::from_str(kind) {
        Ok(kind) => (status, [(header::CONTENT_TYPE, kind)], body).into_response(),
        Err(_) => (StatusCode::BAD_GATEWAY, "the Rattle handler gave a bad content type\n").into_response(),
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
    calculator()?;
    api()?;

    let address = std::env::args().nth(1).unwrap_or_else(|| String::from("127.0.0.1:3000"));
    let app = Router::new()
        .route("/", get(|| async { Html(include_str!("index.html")) }))
        .route("/calc/{command}", get(calc))
        .route("/api/{*route}", any(rattle_api))
        .layer(DefaultBodyLimit::max(MOST_BYTES))
        .with_state(Arc::new(Semaphore::new(MOST_GUESTS)));
    let listener = tokio::net::TcpListener::bind(&address).await?;
    println!("listening on http://{}", listener.local_addr()?);
    axum::serve(listener, app).with_graceful_shutdown(stop_signal()).await?;
    Ok(())
}
