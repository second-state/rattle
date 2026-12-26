// SPDX-License-Identifier: Apache-2.0

//! An axum server whose request handlers are Rattle functions.
//!
//! The Rattle compiler wrote the crate in `handlers/` as one WebAssembly module, which exports each handler
//! by its name. axum maps each route to one of them, and WasmEdge, which is linked into this executable,
//! calls it.
//!
//! | Route | Rattle function |
//! |---|---|
//! | `GET /fib/{index}` | `fibonacci(index: u32) -> Option<u128>` |
//! | `POST /upper` | `upper(text: &[u8]) -> Vec<u8>` |
//! | `POST /reverse` | `reversed(text: &[u8]) -> Vec<u8>` |
//! | `POST /lines` | `count(text: &[u8], wanted: u8) -> usize` |

use std::collections::HashMap;

use axum::body::Bytes;
use axum::extract::Path;
use axum::http::StatusCode;
use axum::response::{Html, IntoResponse, Response};
use axum::routing::{get, post};
use axum::Router;
use wasmedge_sdk::vm::SyncInst;
use wasmedge_sdk::{params, AsInstance, Module, Store, Vm, WasmVal, WasmValue};

/// The module that the first step of the README compiled from `handlers/`.
static HANDLERS: &[u8] = include_bytes!("../handlers.wasm");

type Error = Box<dyn std::error::Error>;

/// A fresh instance of the module, with its own memory. It imports nothing, so it can reach nothing of the
/// host.
fn instance() -> Result<Vm<'static, dyn SyncInst>, Error> {
    let mut vm = Vm::new(Store::new(None, HashMap::new())?);
    vm.register_module(None, Module::from_bytes(None, HANDLERS)?)?;
    Ok(vm)
}

/// Copies bytes into the instance's memory, and gives what a Rattle function takes for a `&[u8]`: their
/// address and their length. The module's `allocate` makes the room.
fn put(vm: &mut Vm<dyn SyncInst>, bytes: &[u8]) -> Result<(i64, i64), Error> {
    let length = bytes.len() as i64;
    let address = vm.run_func(None, "allocate", params!(length))?[0].to_i64();
    let mut memory = vm.active_module_mut().ok_or("no instance")?.get_memory_mut("memory")?;
    memory.set_data(bytes, address as u64)?;
    Ok((address, length))
}

/// Reads the bytes of a `Vec<u8>` that a Rattle function returned, which is three numbers: its address, its
/// capacity and its length.
fn take(vm: &Vm<dyn SyncInst>, returned: &[WasmValue]) -> Result<Vec<u8>, Error> {
    let (address, length) = (returned[0].to_i64() as u64, returned[2].to_i64() as u64);
    let memory = vm.active_module().ok_or("no instance")?.get_memory_ref("memory")?;
    Ok(memory.get_data(address, length)?)
}

/// `fibonacci(index: u32) -> Option<u128>`. An `Option<u128>` is four numbers: whether it is a `Some`,
/// nothing, and the two halves of the number.
fn fibonacci(index: u32) -> Result<Option<u128>, Error> {
    let returned = instance()?.run_func(None, "fibonacci", params!(index as i32))?;
    let (low, high) = (returned[2].to_i64() as u64, returned[3].to_i64() as u64);
    Ok((returned[0].to_i64() != 0).then_some((high as u128) << 64 | low as u128))
}

/// `upper(text: &[u8]) -> Vec<u8>` and `reversed(text: &[u8]) -> Vec<u8>`.
fn text_to_text(name: &str, text: &[u8]) -> Result<Vec<u8>, Error> {
    let mut vm = instance()?;
    let (address, length) = put(&mut vm, text)?;
    let returned = vm.run_func(None, name, params!(address, length))?;
    take(&vm, &returned)
}

/// `count(text: &[u8], wanted: u8) -> usize`.
fn count(text: &[u8], wanted: u8) -> Result<i64, Error> {
    let mut vm = instance()?;
    let (address, length) = put(&mut vm, text)?;
    Ok(vm.run_func(None, "count", params!(address, length, wanted as i32))?[0].to_i64())
}

/// The answer to a request: what the Rattle function returned, or why it didn't return.
fn answer(result: Result<impl IntoResponse, Error>) -> Response {
    match result {
        Ok(returned) => returned.into_response(),
        Err(error) => (StatusCode::BAD_GATEWAY, format!("the Rattle handler failed: {error}\n")).into_response(),
    }
}

async fn fib(Path(index): Path<u32>) -> Response {
    answer(fibonacci(index).map(|number| match number {
        Some(number) => (StatusCode::OK, format!("fib({index}) = {number}\n")),
        None => (StatusCode::BAD_REQUEST, format!("fib({index}) doesn't fit in 128 bits\n")),
    }))
}

async fn upper(body: Bytes) -> Response {
    answer(text_to_text("upper", &body))
}

async fn reverse(body: Bytes) -> Response {
    answer(text_to_text("reversed", &body))
}

async fn lines(body: Bytes) -> Response {
    answer(count(&body, b'\n').map(|count| format!("{count}\n")))
}

#[tokio::main]
async fn main() -> Result<(), Error> {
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
