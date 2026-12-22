// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! `rattle-wasm --crate-name NAME --output FILE [--stack-bytes COUNT] MIR...`
//!
//! Compiles a program's MIR, which is every crate's file from `rattle mir`, to a WebAssembly module
//! for WASI preview 1. It is the `wasm` step of `rattle`, as a program of its own.

use base::ItemId;
use cli::disk;
use cli::header::Kind;
use codegen::Unit;
use limits::CompilationConfig;
use mir_library::Foreign;
use wasm_backend::{Options, Program};

const USAGE: &str = "usage: rattle-wasm --crate-name NAME --output FILE [--stack-bytes COUNT] [--max-type-depth COUNT] MIR...";

fn run(words: &[String]) -> Result<(), String> {
    let (mut name, mut output) = (None, None);
    let mut options = Options::new();
    let mut limits = CompilationConfig::default();
    let mut inputs = Vec::new();
    let mut index = 0;
    while index < words.len() {
        let word = words[index].as_str();
        index += 1;
        if !word.starts_with("--") {
            inputs.push(word);
            continue;
        }
        let Some(value) = words.get(index) else {
            return Err(String::from(USAGE));
        };
        index += 1;
        match word {
            "--crate-name" => name = Some(value.as_str()),
            "--output" => output = Some(value.as_str()),
            "--stack-bytes" => match value.parse::<u64>() {
                Ok(count) => options.stack_bytes = count,
                Err(_) => return Err(String::from(USAGE)),
            },
            "--max-type-depth" => match value.parse::<u32>() {
                Ok(count) => limits = CompilationConfig::new(count),
                Err(_) => return Err(String::from(USAGE)),
            },
            _ => return Err(String::from(USAGE)),
        }
    }
    let (Some(name), Some(output)) = (name, output) else {
        return Err(String::from(USAGE));
    };

    let mut units = Vec::new();
    for path in &inputs {
        let (_, (unit, _)) = disk::read_with_limits::<(Unit, Foreign)>(path, Kind::Mir, limits)?;
        units.push(unit);
    }
    let mut program = Program::new(limits);
    for unit in &units {
        for function in unit.functions() {
            program.add_function(function.id(), function.name().as_str(), function.item().clone());
        }
        for declaration in unit.declarations() {
            program.add_declaration(declaration.id(), declaration.item().clone());
        }
    }
    let main = ItemId::root(name).child("main");
    let built = match wasm_backend::build(&program, main, &options) {
        Ok(built) => built,
        Err(reason) => return Err(format!("error: {reason}")),
    };
    for note in &built.notes {
        eprintln!("warning: this aborts if the program reaches it: {note}");
    }
    if !built.absent.is_empty() {
        eprintln!("note: WASI has nothing for these system calls, which fail with ENOSYS: {}", built.absent.join(" "));
    }
    disk::write(output, &built.bytes)
}

fn main() {
    let words: Vec<String> = std::env::args().skip(1).collect();
    if let Err(message) = run(&words) {
        eprintln!("{message}");
        std::process::exit(1);
    }
}
