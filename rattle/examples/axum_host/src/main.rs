// SPDX-License-Identifier: Apache-2.0

//! An axum server whose request handlers are Rattle functions.
//!
//! axum maps each route to one Rattle function. Each function is a program of its own under `handlers/`,
//! which the Rattle compiler wrote as a WebAssembly module. WasmEdge is linked into this executable, and so
//! are the modules.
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
use std::thread;

use axum::body::Bytes;
use axum::extract::Path;
use axum::http::StatusCode;
use axum::response::{Html, IntoResponse, Response};
use axum::routing::{get, post};
use axum::Router;
use wasmedge_sdk::vm::SyncInst;
use wasmedge_sdk::wasi::WasiModule;
use wasmedge_sdk::{params, LogManager, Module, Store, Vm};

// The modules that the first step of the README compiled from `handlers/NAME/src/main.rt`.
static FIB: &[u8] = include_bytes!("../fib.wasm");
static UPPER: &[u8] = include_bytes!("../upper.wasm");
static REVERSE: &[u8] = include_bytes!("../reverse.wasm");
static LINES: &[u8] = include_bytes!("../lines.wasm");

/// What a Rattle program left: the status that its `main` returned, and what it wrote to its output.
type Finished = Result<(u32, Vec<u8>), String>;

/// Runs a Rattle program in WasmEdge, as `wasmedge MODULE ARGUMENT` does, with `input` as its standard
/// input. Each run is a fresh instance with its own memory, and with no file or socket of the host.
fn run(module: &[u8], argument: &str, input: &[u8]) -> Finished {
    // The program reads its input from one pipe and writes its output to another.
    let (input_read, mut input_write) = io::pipe().map_err(|error| error.to_string())?;
    let (output_read, output_write) = io::pipe().map_err(|error| error.to_string())?;

    // Two threads fill and empty the pipes while the program runs, so that a full pipe can't block it.
    thread::scope(|scope| {
        scope.spawn(move || {
            let _ = input_write.write_all(input);
        });
        let output = scope.spawn(move || {
            let (mut pipe, mut bytes) = (output_read, Vec::new());
            let _ = pipe.read_to_end(&mut bytes);
            bytes
        });

        let status = (|| {
            // WASI is how the program sees its arguments and its standard streams. The first argument is
            // the program's name. Its errors go to this server's own.
            // SAFETY: The descriptors stay open until `wasi` is dropped, at the end of this closure.
            let mut wasi = unsafe {
                WasiModule::create_with_fds(
                    Some(vec!["handler", argument]),
                    None,
                    None,
                    input_read.as_raw_fd(),
                    output_write.as_raw_fd(),
                    io::stderr().as_raw_fd(),
                )
            }
            .map_err(|error| error.to_string())?;
            {
                let mut imports: HashMap<String, &mut dyn SyncInst> = HashMap::new();
                imports.insert(wasi.name().into(), wasi.as_mut());
                let mut vm = Vm::new(Store::new(None, imports).map_err(|error| error.to_string())?);
                let module = Module::from_bytes(None, module).map_err(|error| error.to_string())?;
                vm.register_module(None, module).map_err(|error| error.to_string())?;
                // `_start` is the program's `main`, and the only function that a Rattle module exports.
                vm.run_func(None, "_start", params!()).map_err(|error| error.to_string())?;
            }
            Ok(wasi.exit_code())
        })();

        // Closing the program's end of the output lets its reader finish.
        drop((input_read, output_write));
        let output = output.join().unwrap_or_default();
        status.map(|status| (status, output))
    })
}

/// Runs a handler's module off the threads that serve connections, since it runs until its `main` returns.
async fn call(module: &'static [u8], argument: String, input: Bytes) -> Finished {
    tokio::task::spawn_blocking(move || run(module, &argument, &input))
        .await
        .map_err(|error| error.to_string())?
}

/// The answer when a module didn't return 0.
fn failed(finished: Finished) -> Response {
    eprintln!("error: a Rattle handler failed: {finished:?}");
    (StatusCode::BAD_GATEWAY, "the Rattle handler gave no answer\n").into_response()
}

/// `GET /fib/{index}` is `fibonacci(index)`. Its module returns 1 when the function returns `None`.
async fn fib(Path(index): Path<u32>) -> Response {
    match call(FIB, index.to_string(), Bytes::new()).await {
        Ok((0, number)) => format!("fib({index}) = {}\n", String::from_utf8_lossy(&number)).into_response(),
        Ok((1, _)) => {
            (StatusCode::BAD_REQUEST, format!("fib({index}) doesn't fit in 128 bits\n")).into_response()
        }
        other => failed(other),
    }
}

/// `POST /upper` is `upper(body)`.
async fn upper(body: Bytes) -> Response {
    match call(UPPER, String::new(), body).await {
        Ok((0, text)) => text.into_response(),
        other => failed(other),
    }
}

/// `POST /reverse` is `reversed(body)`.
async fn reverse(body: Bytes) -> Response {
    match call(REVERSE, String::new(), body).await {
        Ok((0, text)) => text.into_response(),
        other => failed(other),
    }
}

/// `POST /lines` is `count(body, b'\n')`.
async fn lines(body: Bytes) -> Response {
    match call(LINES, String::new(), body).await {
        Ok((0, count)) => format!("{}\n", String::from_utf8_lossy(&count)).into_response(),
        other => failed(other),
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    // WasmEdge otherwise logs each instance that it makes.
    LogManager::log_error_info();

    let app = Router::new()
        .route("/", get(|| async { Html(include_str!("index.html")) }))
        .route("/fib/{index}", get(fib))
        .route("/upper", post(upper))
        .route("/reverse", post(reverse))
        .route("/lines", post(lines));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:3000").await?;
    println!("listening on http://127.0.0.1:3000");
    axum::serve(listener, app).await?;
    Ok(())
}
