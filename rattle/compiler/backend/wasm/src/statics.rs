// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! The data: each static's first value, and the tables of witnesses.

use crate::function::request;
use crate::state::{Callee, Compiler, R};
use base::ItemId;
use layout::{Concrete, Environment, View};
use mir::{Constant, Declaration};

fn resolve(environment: &Environment, ty: mir::Ty) -> R<Concrete> {
    match environment.resolve(ty) {
        Ok(found) => Ok(found),
        Err(error) => Err(format!("a constant's type has no value ({error:?})")),
    }
}

fn lookup(environment: &Environment, index: u32) -> R<Concrete> {
    match environment.lookup(index) {
        Ok(found) => Ok(found),
        Err(error) => Err(format!("a constant's term has no value ({error:?})")),
    }
}

/// Writes a static's first value at its address.
pub fn fill_static(cx: &mut Compiler<'_>, id: ItemId) -> R<()> {
    let Some(declaration) = cx.find_static(id) else {
        return Ok(());
    };
    let Declaration::Static(item) = declaration.get() else {
        return Ok(());
    };
    let address = cx.static_address(id)?;
    let environment = cx.item_environment(item.terms.clone())?;
    write_constant(cx, &environment, address, item.initial)
}

fn write_constant(cx: &mut Compiler<'_>, environment: &Environment, address: u64, constant: Constant<'_>) -> R<()> {
    match constant {
        Constant::Scalar(ty, bits) => {
            let size = cx.info(resolve(environment, ty)?)?.size;
            let bytes = bits.to_le_bytes();
            cx.write_data(address, &bytes[..(size.min(16) as usize)]);
        }
        Constant::Aggregate(ty, variant, fields) => {
            let ty = resolve(environment, ty)?;
            cx.info(ty)?;
            if let View::Array(element, _) | View::Simd(element, _) = cx.types.view(ty) {
                let size = cx.info(element)?.size;
                if size == 1
                    && let Some(bytes) = fields.as_bytes()
                {
                    cx.write_data(address, bytes);
                    return Ok(());
                }
                let mut at = address;
                for field in fields {
                    write_constant(cx, environment, at, field)?;
                    at += size;
                }
                return Ok(());
            }
            let mut index = 0u64;
            for field in fields {
                let (offset, _) = cx.field(ty, variant, index)?;
                write_constant(cx, environment, address + offset, field)?;
                index += 1;
            }
            let tag = cx.tag_info(ty)?;
            if let Some(Some(number)) = tag.tags.get(variant as usize) {
                let bytes = number.to_le_bytes();
                cx.write_data(address + tag.offset, &bytes[..(tag.size.min(8) as usize)]);
            }
        }
        Constant::Repeat(ty, count, element) => {
            let ty = resolve(environment, ty)?;
            let (View::Array(of, _) | View::Simd(of, _)) = cx.types.view(ty) else {
                return Err(String::from("a repeated constant is no array"));
            };
            let size = cx.info(of)?.size;
            if size == 0 || count == 0 {
                return Ok(());
            }
            write_constant(cx, environment, address, element.get())?;
            let first = cx.read_data(address, size);
            let mut is_zero = true;
            for byte in &first {
                if *byte != 0 {
                    is_zero = false;
                }
            }
            if !is_zero {
                for index in 1..count {
                    cx.write_data(address + index * size, &first);
                }
            }
        }
        Constant::Function(id, indices) => {
            let mut arguments = Vec::new();
            for index in indices {
                arguments.push(lookup(environment, index)?);
            }
            // A function that can't be had is a null pointer, which traps if it is called.
            if let Ok(own) = request(cx, Callee { id, arguments }) {
                let pointer = cx.function_pointer(own);
                cx.write_word(address, pointer);
            }
        }
        Constant::Table(index) => {
            let table = cx.table_of(lookup(environment, index)?)?;
            cx.write_word(address, table);
        }
        Constant::Static(id, offset) => {
            let pointer = cx.static_address(id)? + offset;
            cx.write_word(address, pointer);
        }
    }
    Ok(())
}

/// Fills in a witness's table: row `i` has the pointer to method `i`, and then the table of part `i`.
pub fn fill_table(cx: &mut Compiler<'_>, witness: Concrete, address: u64) -> R<()> {
    let View::Witness(id) = cx.types.view(witness) else {
        return Ok(());
    };
    let Some(Declaration::Impl(found)) = cx.types.declaration(id) else {
        return Err(String::from("an impl is missing"));
    };
    let trait_id = found.trait_id;
    for index in 0..found.methods.len() as u32 {
        // A method with generic parameters of its own has no one instance, so its row stays null.
        let Ok((id, arguments)) = cx.types.method(witness, trait_id, index) else {
            continue;
        };
        if let Ok(own) = request(cx, Callee { id, arguments }) {
            let pointer = cx.function_pointer(own);
            cx.write_word(address + 16 * index as u64, pointer);
        }
    }
    for index in 0..found.parts.len() as u32 {
        let Ok(part) = cx.types.part(witness, index) else {
            continue;
        };
        if let Ok(table) = cx.table_of(part) {
            cx.write_word(address + 16 * index as u64 + 8, table);
        }
    }
    Ok(())
}
