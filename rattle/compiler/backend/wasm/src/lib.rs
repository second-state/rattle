// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Compiles a whole program's MIR to a WebAssembly module that runs under WASI preview 1.
//!
//! MIR keeps its generic functions, and WebAssembly has no way to run one for a type that isn't known
//! until the program runs. So this starts from `main` and compiles each function once for each set of
//! generic arguments that is reached. See the `README.md` for the data model.

mod emit;
mod function;
mod intrinsics;
mod state;
mod statics;
mod values;
mod vectors;
mod wide;

use crate::emit::{Code, Signature, Val};
use crate::state::{Callee, Compiler, IMPORTS};
use base::ItemId;

pub use crate::state::Program;

pub struct Options {
    /// The size of the stack in linear memory, in bytes.
    pub stack_bytes: u64,
}

impl Options {
    pub fn new() -> Self {
        Options { stack_bytes: 1 << 20 }
    }
}

pub struct Output {
    pub bytes: Vec<u8>,
    /// What couldn't be compiled. The module aborts if it reaches any of that.
    pub notes: Vec<String>,
    /// The system calls that the module answers with `ENOSYS`, since WASI has nothing for them.
    pub absent: Vec<String>,
}

const PAGE: u64 = 65536;

/// A program whose generic functions are used at ever new types has no end of instances.
const MOST_INSTANCES: usize = 150_000;

/// Compiles the program whose entry point is `main`, which takes nothing and returns a `u8`.
pub fn build(program: &Program, main: ItemId, options: &Options) -> Result<Output, String> {
    // The first time shows which imports the program uses and how much room its thread locals
    // take, and the second has only those imports. So a program without sockets runs on any host
    // that has WASI.
    let (_, used, locals) = build_with(program, main, options, &[], 0)?;
    let (output, _, _) = build_with(program, main, options, &used, locals.next_multiple_of(16))?;
    Ok(output)
}

fn build_with(
    program: &Program,
    main: ItemId,
    options: &Options,
    enabled: &[bool],
    tls_capacity: u64,
) -> Result<(Output, Vec<bool>, u64), String> {
    let stack_bytes = options.stack_bytes.next_multiple_of(16).max(4096);
    let mut cx = Compiler::new(program, stack_bytes, enabled, tls_capacity);
    for (_, params, has_result) in IMPORTS.iter() {
        cx.signature(Signature {
            params: params.to_vec(),
            result: if *has_result { Some(Val::I32) } else { None },
        });
    }
    if cx.function(main).is_none() {
        return Err(String::from("the program has no `main`"));
    }
    let main_own = function::request(
        &mut cx,
        Callee {
            id: main,
            arguments: Vec::new(),
        },
    )?;
    let main_type = cx.function_types[main_own as usize];
    let main_signature = cx.signatures()[main_type as usize].clone();
    if !main_signature.params.is_empty() {
        return Err(String::from("`main` takes arguments"));
    }
    let start_own = if cx.support_id("start").is_some() {
        Some(function::support(&mut cx, "start")?)
    } else {
        None
    };

    // The instances that open a witness, with how many witnesses they knew of each trait.
    let mut openers: Vec<(u32, state::Callee, Vec<(ItemId, usize)>)> = Vec::new();
    loop {
        if cx.function_types.len() > MOST_INSTANCES {
            return Err(format!(
                "the program has more than {MOST_INSTANCES} instances of its generic functions, so it likely has no end of them"
            ));
        }
        if let Some((index, callee)) = cx.queue.pop() {
            cx.opened.clear();
            let compiled = function::compile(&mut cx, &callee);
            if !cx.opened.is_empty() {
                openers.push((index, callee.clone(), cx.opened.clone()));
            }
            let body = match compiled {
                Ok(body) => body,
                Err(reason) => {
                    let name = cx.names[index as usize].clone();
                    cx.notes.push(format!("{name}: {reason}"));
                    let ty = cx.function_types[index as usize];
                    let signature = cx.signatures()[ty as usize].clone();
                    function::stub(&signature)
                }
            };
            cx.bodies[index as usize] = body;
            continue;
        }
        if let Some(id) = cx.pending_statics.pop() {
            statics::fill_static(&mut cx, id)?;
            continue;
        }
        if let Some((witness, address)) = cx.pending_tables.pop() {
            statics::fill_table(&mut cx, witness, address)?;
            continue;
        }
        // An instance that opened a witness before the program had the tables of all of them is
        // compiled again, which may add more.
        let mut kept = Vec::new();
        for (index, callee, opened) in openers {
            if opened.iter().all(|(id, count)| cx.witnesses_of(*id).len() == *count) {
                kept.push((index, callee, opened));
            } else {
                cx.queue.push((index, callee));
            }
        }
        openers = kept;
        if !cx.queue.is_empty() {
            continue;
        }
        break;
    }

    // What the host calls: the runtime's start, `main`, and then an exit with what `main` returned.
    let mut code = Code::new();
    if let Some(own) = start_own {
        code.call(cx.wasm_index(own));
    }
    code.call(cx.wasm_index(main_own));
    match main_signature.result {
        Some(Val::I32) => {}
        Some(Val::I64) => code.op(emit::I32_WRAP_I64),
        Some(_) => return Err(String::from("`main` returns a float")),
        None => code.i32_const(0),
    }
    code.call(state::PROC_EXIT);
    code.op(emit::UNREACHABLE);
    let entry = cx.add_function(
        "_start",
        Signature {
            params: Vec::new(),
            result: None,
        },
        emit::function_body(&[], &code),
    );

    let output = Output {
        bytes: assemble(&cx, entry),
        notes: cx.notes.clone(),
        absent: cx.absent.clone(),
    };
    Ok((output, cx.used_imports.clone(), cx.tls_used))
}

fn assemble(cx: &Compiler<'_>, entry: u32) -> Vec<u8> {
    let mut out = Vec::new();
    out.extend_from_slice(&[0x00, 0x61, 0x73, 0x6d, 0x01, 0x00, 0x00, 0x00]);

    let mut types = Vec::new();
    emit::write_u32(&mut types, cx.signatures().len() as u32);
    for signature in cx.signatures() {
        types.push(0x60);
        emit::write_u32(&mut types, signature.params.len() as u32);
        for param in &signature.params {
            types.push(param.byte());
        }
        match signature.result {
            Some(result) => {
                types.push(1);
                types.push(result.byte());
            }
            None => types.push(0),
        }
    }
    emit::write_section(&mut out, 1, &types);

    // The types of the imports were the first to be added, in their order.
    let mut imports = Vec::new();
    let mut count = 0;
    for index in 0..IMPORTS.len() {
        if cx.has_import(index) {
            count += 1;
        }
    }
    emit::write_u32(&mut imports, count);
    for (index, (name, params, has_result)) in IMPORTS.iter().enumerate() {
        if !cx.has_import(index) {
            continue;
        }
        let wanted = Signature {
            params: params.to_vec(),
            result: if *has_result { Some(Val::I32) } else { None },
        };
        let mut ty = index;
        for (own, signature) in cx.signatures().iter().enumerate() {
            if *signature == wanted {
                ty = own;
                break;
            }
        }
        emit::write_name(&mut imports, "wasi_snapshot_preview1");
        emit::write_name(&mut imports, name);
        imports.push(0);
        emit::write_u32(&mut imports, ty as u32);
    }
    emit::write_section(&mut out, 2, &imports);

    let mut functions = Vec::new();
    emit::write_u32(&mut functions, cx.function_types.len() as u32);
    for ty in &cx.function_types {
        emit::write_u32(&mut functions, *ty);
    }
    emit::write_section(&mut out, 3, &functions);

    let mut table = Vec::new();
    table.push(1);
    table.push(0x70);
    table.push(0);
    emit::write_u32(&mut table, cx.table.len() as u32);
    emit::write_section(&mut out, 4, &table);

    let mut data = cx.data.clone();
    while let Some(0) = data.last() {
        data.pop();
    }
    let end = cx.data_base() + cx.data.len() as u64;
    let mut memory = Vec::new();
    memory.push(1);
    memory.push(0);
    emit::write_u32(&mut memory, (end.next_multiple_of(PAGE) / PAGE) as u32 + 1);
    emit::write_section(&mut out, 5, &memory);

    let mut globals = Vec::new();
    globals.push(1);
    globals.push(Val::I32.byte());
    globals.push(1);
    let mut top = Code::new();
    top.u32_const(cx.stack_top() as u32);
    top.op(emit::END);
    globals.extend_from_slice(&top.bytes);
    emit::write_section(&mut out, 6, &globals);

    let mut exports = Vec::new();
    exports.push(2);
    emit::write_name(&mut exports, "memory");
    exports.push(2);
    exports.push(0);
    emit::write_name(&mut exports, "_start");
    exports.push(0);
    emit::write_u32(&mut exports, cx.wasm_index(entry));
    emit::write_section(&mut out, 7, &exports);

    if cx.table.len() > 1 {
        let mut elements = Vec::new();
        elements.push(1);
        elements.push(0);
        let mut first = Code::new();
        first.i32_const(1);
        first.op(emit::END);
        elements.extend_from_slice(&first.bytes);
        emit::write_u32(&mut elements, cx.table.len() as u32 - 1);
        for own in &cx.table[1..] {
            emit::write_u32(&mut elements, cx.wasm_index(*own));
        }
        emit::write_section(&mut out, 9, &elements);
    }

    let mut code = Vec::new();
    emit::write_u32(&mut code, cx.bodies.len() as u32);
    for body in &cx.bodies {
        code.extend_from_slice(body);
    }
    emit::write_section(&mut out, 10, &code);

    if !data.is_empty() {
        let mut segments = Vec::new();
        segments.push(1);
        segments.push(0);
        let mut base = Code::new();
        base.u32_const(cx.data_base() as u32);
        base.op(emit::END);
        segments.extend_from_slice(&base.bytes);
        emit::write_u32(&mut segments, data.len() as u32);
        segments.extend_from_slice(&data);
        emit::write_section(&mut out, 11, &segments);
    }

    // The functions' names, for a trap's backtrace.
    let mut names = Vec::new();
    emit::write_u32(&mut names, cx.names.len() as u32);
    for (own, name) in cx.names.iter().enumerate() {
        emit::write_u32(&mut names, cx.wasm_index(own as u32));
        emit::write_name(&mut names, name);
    }
    let mut section = Vec::new();
    emit::write_name(&mut section, "name");
    section.push(1);
    emit::write_u32(&mut section, names.len() as u32);
    section.extend_from_slice(&names);
    emit::write_section(&mut out, 0, &section);
    out
}
