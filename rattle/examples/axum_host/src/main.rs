// SPDX-License-Identifier: Apache-2.0

//! An axum server whose request handlers are Rattle functions.
//!
//! This file has no handler of its own. It passes each request to the WebAssembly module that the Rattle
//! compiler wrote from `handlers/src/main.rt`, and sends back what the module answers. WasmEdge is linked
//! into this executable, and so is the module. Each request gets a fresh instance of it, with its own
//! memory, arguments and standard streams, and no directory or socket of the host.

use std::collections::HashMap;
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::sync::{Arc, OnceLock};
use std::thread;

use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::{header, Method, StatusCode, Uri};
use axum::response::{Html, IntoResponse, Response};
use axum::routing::get;
use axum::Router;
use tokio::sync::Semaphore;
use wasmedge_sdk::vm::SyncInst;
use wasmedge_sdk::wasi::WasiModule;
use wasmedge_sdk::{params, LogManager, Module, Store, Vm};

/// The handlers, as the first step of the README compiled them from Rattle.
static HANDLERS: &[u8] = include_bytes!("../handlers.wasm");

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

/// The module, which is read and validated once. Each request makes its own instance of it.
fn handlers() -> Result<Module, String> {
    static CELL: OnceLock<Module> = OnceLock::new();
    if let Some(module) = CELL.get() {
        return Ok(module.clone());
    }
    let module = Module::from_bytes(None, HANDLERS).map_err(|error| format!("the module is invalid: {error}"))?;
    Ok(CELL.get_or_init(|| module).clone())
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

/// Passes a request to the Rattle handlers: `handlers METHOD PATH`, with the body as the standard input.
/// They pick the route, and write a line with the status and then the body.
async fn rattle(State(guests): State<Arc<Semaphore>>, method: Method, uri: Uri, body: Bytes) -> Response {
    let plain = |status: StatusCode, body: Vec<u8>| {
        (status, [(header::CONTENT_TYPE, "text/plain; charset=utf-8")], body).into_response()
    };
    let failed = |message: String| {
        eprintln!("error: {message}");
        plain(StatusCode::BAD_GATEWAY, b"the Rattle handlers gave no answer\n".to_vec())
    };
    let arguments = [String::from("handlers"), method.to_string(), uri.path().to_string()];
    // An argument reaches WASI as a C string.
    if arguments.iter().any(|it| it.contains('\0')) {
        return plain(StatusCode::BAD_REQUEST, b"a NUL byte isn't allowed\n".to_vec());
    }
    // A module runs off the threads that serve connections, and at most `MOST_GUESTS` run at once.
    let Ok(_permit) = guests.acquire_owned().await else {
        return failed(String::from("the server is stopping"));
    };
    let task = tokio::task::spawn_blocking(move || {
        let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
        run(handlers()?, &arguments, &body)
    });
    let finished = match task.await.map_err(|error| error.to_string()) {
        Ok(Ok(finished)) => finished,
        Ok(Err(message)) | Err(message) => return failed(message),
    };
    let mut lines = finished.output.splitn(2, |byte| *byte == b'\n');
    let status = lines.next().and_then(|it| std::str::from_utf8(it).ok()).and_then(|it| it.parse::<u16>().ok());
    match (status.and_then(|it| StatusCode::from_u16(it).ok()), finished.status) {
        (Some(status), 0) => plain(status, lines.next().unwrap_or_default().to_vec()),
        (_, status) => failed(format!("status {status}: {}", String::from_utf8_lossy(&finished.errors))),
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
    handlers()?;

    let address = std::env::args().nth(1).unwrap_or_else(|| String::from("127.0.0.1:3000"));
    let app = Router::new()
        .route("/", get(|| async { Html(include_str!("index.html")) }))
        .fallback(rattle)
        .layer(DefaultBodyLimit::max(MOST_BYTES))
        .with_state(Arc::new(Semaphore::new(MOST_GUESTS)));
    let listener = tokio::net::TcpListener::bind(&address).await?;
    println!("listening on http://{}", listener.local_addr()?);
    axum::serve(listener, app).with_graceful_shutdown(stop_signal()).await?;
    Ok(())
}
