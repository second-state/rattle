// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! One instance of a function: its frame, its statements, its calls and its places.
//!
//! A scalar of up to 64 bits is a WebAssembly local. Every other value has a home in the function's
//! frame, which is in linear memory, below the stack pointer in global 0. Such a value is passed by
//! its address, and a result of that kind is written through an address that comes first.

use crate::emit::{self, Code, Signature, Val};
use crate::state::{Callee, Compiler, IMPORTS, Info, Kind, OVERFLOWED, PANICKED, PROC_EXIT, R, STACK_LIMIT, SUPPORT_CRATE, Scalar};
use base::ItemId;
use layout::{Concrete, Environment, View};
use mir::{
    AbortKind, Arm, Body, BulkOp, Declaration, Entry, Function, FunctionRef, GenericArg, Generics, ImplConstant,
    IntTy, List, Local, Operand, Place, Projection, Rvalue, Statement, Term, Ty,
};

/// Where a local's value is.
#[derive(Clone, Copy)]
pub enum Home {
    /// It has no size.
    Nowhere,
    /// A WebAssembly local.
    Local(u32),
    /// At this offset in the frame.
    Frame(u64),
    /// At the address in this WebAssembly local, which the caller owns.
    Borrowed(u32),
}

#[derive(Clone, Copy)]
pub struct Slot {
    pub ty: Concrete,
    pub info: Info,
    pub home: Home,
}

/// A generic argument, as code finds it.
pub enum Generic {
    Known(Concrete),
    /// The address of its table is on the stack, as an `i64`.
    OnStack,
}

pub struct Fx<'c, 'u> {
    pub cx: &'c mut Compiler<'u>,
    pub env: Environment,
    pub slots: Vec<Slot>,
    pub code: Code,
    /// The types of the WebAssembly locals after the parameters.
    locals: Vec<Val>,
    param_count: u32,
    free_i32: Vec<u32>,
    free_i64: Vec<u32>,
    pub fp: u32,
    saved_sp: u32,
    result_pointer: Option<u32>,
    result: Concrete,
    result_info: Info,
    frame_size: u64,
    frame_align: u64,
    /// How many blocks, loops and branches enclose the code being written.
    depth: u32,
    /// The depth just inside each of MIR's blocks and loops.
    labels: Vec<u32>,
    /// In a coroutine, the local with the label that it is on its way to, or all ones once there.
    seek: Option<u32>,
    /// The lane that operands are read in, in the code for one lane of a vector operation.
    pub lane: Option<u64>,
}

/// The labels in a statement, at which a coroutine can go on.
fn labels_in(statement: &Statement<'_>, found: &mut Vec<u32>) {
    match statement {
        Statement::Label(label) => found.push(*label),
        Statement::Block(body) | Statement::Loop(body) => labels_in_body(body.clone(), found),
        Statement::Cond(_, on_true, on_false) => {
            labels_in_body(on_true.clone(), found);
            labels_in_body(on_false.clone(), found);
        }
        Statement::Switch(_, arms, otherwise) => {
            for Arm { keys: _, body } in arms.clone() {
                labels_in_body(body, found);
            }
            labels_in_body(otherwise.clone(), found);
        }
        _ => {}
    }
}

fn labels_in_body(body: Body<'_>, found: &mut Vec<u32>) {
    for statement in body {
        labels_in(&statement, found);
    }
}

fn labels_of(body: &Body<'_>) -> Vec<u32> {
    let mut found = Vec::new();
    labels_in_body(body.clone(), &mut found);
    found
}

/// The type of a function that takes and returns these.
pub fn signature_of(parameters: &[Info], result: Info) -> Signature {
    let mut params = Vec::new();
    if result.kind == Kind::Memory {
        params.push(Val::I32);
    }
    for parameter in parameters {
        match parameter.kind {
            Kind::Zero => {}
            Kind::Word(scalar) => params.push(scalar.val()),
            Kind::Memory => params.push(Val::I32),
        }
    }
    let result = match result.kind {
        Kind::Word(scalar) => Some(scalar.val()),
        _ => None,
    };
    Signature { params, result }
}

fn resolve(env: &Environment, ty: Ty) -> R<Concrete> {
    match env.resolve(ty) {
        Ok(found) => Ok(found),
        Err(error) => Err(format!("a type has no value ({error:?})")),
    }
}

/// The types of an instance's parameters, of its other variables and of its result.
fn types_of(
    cx: &mut Compiler<'_>,
    function: &Function<'_>,
    env: &Environment,
) -> R<(Vec<(Concrete, Info)>, Vec<(Concrete, Info)>, (Concrete, Info))> {
    let mut parameters = Vec::new();
    for ty in function.parameters.clone() {
        let ty = resolve(env, ty)?;
        parameters.push((ty, cx.info(ty)?));
    }
    let mut variables = Vec::new();
    for ty in function.variables.clone() {
        let ty = resolve(env, ty)?;
        variables.push((ty, cx.info(ty)?));
    }
    let result = resolve(env, function.result)?;
    let info = cx.info(result)?;
    Ok((parameters, variables, (result, info)))
}

/// The index of an instance among the module's own functions.
pub fn request(cx: &mut Compiler<'_>, callee: Callee) -> R<u32> {
    let Some(found) = cx.function(callee.id) else {
        return Err(String::from("a function has no MIR"));
    };
    let function = found.item().get();
    let env = cx.instantiate(&function.generics, &callee.arguments)?;
    let (parameters, _, result) = types_of(cx, &function, &env)?;
    let infos: Vec<Info> = parameters.iter().map(|it| it.1).collect();
    Ok(cx.instance(callee, signature_of(&infos, result.1)))
}

/// One of the support crate's functions, which have no generic parameters.
pub fn support(cx: &mut Compiler<'_>, name: &str) -> R<u32> {
    let Some(id) = cx.support_id(name) else {
        return Err(format!(
            "the program needs `{SUPPORT_CRATE}::{name}`, so list the crate `{SUPPORT_CRATE}` among its libraries"
        ));
    };
    request(
        cx,
        Callee {
            id,
            arguments: Vec::new(),
        },
    )
}

fn mark_assigned(body: Body<'_>, assigned: &mut Vec<bool>) {
    for statement in body {
        let target = match statement {
            Statement::Assign(target, _)
            | Statement::Vector(target, _)
            | Statement::Bulk(target, _, _)
            | Statement::Call(target, _, _)
            | Statement::ReadConstant(target, _, _, _) => Some(target),
            Statement::WithStorage(target, _, inner) => {
                mark_assigned(inner, assigned);
                Some(target)
            }
            Statement::WithWitness(_, _, _, _, inner)
            | Statement::Block(inner)
            | Statement::Loop(inner) => {
                mark_assigned(inner, assigned);
                None
            }
            Statement::Cond(_, on_true, on_false) => {
                mark_assigned(on_true, assigned);
                mark_assigned(on_false, assigned);
                None
            }
            Statement::Switch(_, arms, otherwise) => {
                for Arm { keys: _, body } in arms {
                    mark_assigned(body, assigned);
                }
                mark_assigned(otherwise, assigned);
                None
            }
            _ => None,
        };
        if let Some(target) = target
            && (target as usize) < assigned.len()
        {
            assigned[target as usize] = true;
        }
    }
}

/// A body that only aborts, for an instance that can't be compiled.
pub fn stub(signature: &Signature) -> Vec<u8> {
    let _ = signature;
    let mut code = Code::new();
    code.i32_const(OVERFLOWED);
    code.call(PROC_EXIT);
    code.op(emit::UNREACHABLE);
    emit::function_body(&[], &code)
}

/// The body of one of the support crate's functions that stand for an import or an instruction,
/// if this is one. Its parameters and its result are words.
fn supplied(cx: &mut Compiler<'_>, callee: &Callee) -> R<Option<Vec<u8>>> {
    let raw = ItemId::root(SUPPORT_CRATE).child("raw");
    let mut code = Code::new();
    if callee.id == raw.child("memory_grow") {
        code.local_get(0);
        code.op(emit::I32_WRAP_I64);
        code.memory_grow();
        code.op(emit::I64_EXTEND_I32_S);
        return Ok(Some(emit::function_body(&[], &code)));
    }
    if callee.id == raw.child("memory_size") {
        code.memory_size();
        code.op(emit::I64_EXTEND_I32_U);
        return Ok(Some(emit::function_body(&[], &code)));
    }
    if callee.id == raw.child("memory_fill") {
        for local in 0..3 {
            code.local_get(local);
            code.op(emit::I32_WRAP_I64);
        }
        code.memory_fill();
        code.i64_const(0);
        return Ok(Some(emit::function_body(&[], &code)));
    }
    for (index, (name, params, has_result)) in IMPORTS.iter().enumerate() {
        if callee.id != raw.child(name) {
            continue;
        }
        let Some(found) = cx.function(callee.id) else {
            return Ok(None);
        };
        if found.item().get().parameters.len() != params.len() {
            return Err(format!("`{SUPPORT_CRATE}::raw::{name}` takes another number of arguments than the import"));
        }
        for (local, param) in params.iter().enumerate() {
            code.local_get(local as u32);
            if *param == Val::I32 {
                code.op(emit::I32_WRAP_I64);
            }
        }
        let import = cx.import(index)?;
        code.call(import);
        if *has_result {
            code.op(emit::I64_EXTEND_I32_U);
        } else {
            code.op(emit::UNREACHABLE);
        }
        return Ok(Some(emit::function_body(&[], &code)));
    }
    Ok(None)
}

/// Compiles an instance, and gives its body.
pub fn compile(cx: &mut Compiler<'_>, callee: &Callee) -> R<Vec<u8>> {
    if let Some(body) = supplied(cx, callee)? {
        return Ok(body);
    }
    let Some(found) = cx.function(callee.id) else {
        return Err(String::from("a function has no MIR"));
    };
    let function = found.item().get();
    let env = cx.instantiate(&function.generics, &callee.arguments)?;
    let (parameters, variables, result) = types_of(cx, &function, &env)?;

    let mut assigned = vec![false; parameters.len()];
    mark_assigned(function.body.clone(), &mut assigned);

    let mut slots = Vec::new();
    let mut next_param = 0u32;
    let result_pointer = if result.1.kind == Kind::Memory {
        next_param += 1;
        Some(0)
    } else {
        None
    };
    // A parameter in memory that the body assigns to is copied to the frame first.
    let mut copies: Vec<(u32, usize)> = Vec::new();
    for (index, (ty, info)) in parameters.iter().enumerate() {
        let home = match info.kind {
            Kind::Zero => Home::Nowhere,
            Kind::Word(_) => {
                next_param += 1;
                Home::Local(next_param - 1)
            }
            Kind::Memory => {
                next_param += 1;
                if assigned[index] {
                    copies.push((next_param - 1, index));
                }
                Home::Borrowed(next_param - 1)
            }
        };
        slots.push(Slot {
            ty: *ty,
            info: *info,
            home,
        });
    }
    let mut fx = Fx {
        cx,
        env,
        slots,
        code: Code::new(),
        locals: Vec::new(),
        param_count: next_param,
        free_i32: Vec::new(),
        free_i64: Vec::new(),
        fp: 0,
        saved_sp: 0,
        result_pointer,
        result: result.0,
        result_info: result.1,
        frame_size: 0,
        frame_align: 16,
        depth: 0,
        labels: Vec::new(),
        seek: None,
        lane: None,
    };
    fx.fp = fx.new_local(Val::I32);
    fx.saved_sp = fx.new_local(Val::I32);
    for (ty, info) in variables.iter() {
        let home = fx.new_home(*info);
        fx.slots.push(Slot {
            ty: *ty,
            info: *info,
            home,
        });
    }
    for (wasm_local, index) in copies {
        let info = fx.slots[index].info;
        let offset = fx.frame_space(info.size, info.align);
        fx.slots[index].home = Home::Frame(offset);
        fx.push_frame_address(offset);
        fx.code.local_get(wasm_local);
        fx.copy_bytes(info.size);
    }

    if let Entry::Resume(tag, tag_local, label_count) = function.entry {
        // A coroutine goes on from the label that its tag names. The code has no jumps into the
        // middle of a body, so it walks there: on the way, a statement without the label is left
        // out, and one with it is gone into.
        fx.assign(tag_local, &Rvalue::Load(tag))?;
        let seek = fx.new_local(Val::I64);
        fx.push_as_i64(Operand::Copy(tag_local))?;
        fx.code.local_tee(seek);
        fx.code.u64_const(label_count as u64);
        fx.code.op(emit::I64_GE_U);
        fx.code.if_();
        fx.abort(AbortKind::UserAbort);
        fx.code.end();
        fx.seek = Some(seek);
    }
    fx.body(function.body.clone())?;
    fx.code.op(emit::UNREACHABLE);

    let mut whole = Code::new();
    whole.global_get(0);
    whole.local_tee(fx.saved_sp);
    whole.u32_const(fx.frame_size as u32);
    whole.op(emit::I32_SUB);
    whole.i32_const(-(fx.frame_align as i32));
    whole.op(emit::I32_AND);
    whole.local_tee(fx.fp);
    whole.u32_const(STACK_LIMIT as u32);
    whole.op(emit::I32_LT_U);
    whole.local_get(fx.fp);
    whole.local_get(fx.saved_sp);
    whole.op(emit::I32_GT_U);
    whole.op(emit::I32_OR);
    whole.if_();
    whole.i32_const(OVERFLOWED);
    whole.call(PROC_EXIT);
    whole.op(emit::UNREACHABLE);
    whole.end();
    whole.local_get(fx.fp);
    whole.global_set(0);
    whole.append(&fx.code);
    if fx.frame_size >= 1 << 30 {
        return Err(String::from("a frame is too large"));
    }
    Ok(emit::function_body(&fx.locals, &whole))
}

impl<'c, 'u> Fx<'c, 'u> {
    // ---- Locals and the frame

    pub fn new_local(&mut self, val: Val) -> u32 {
        self.locals.push(val);
        self.param_count + self.locals.len() as u32 - 1
    }

    /// A scratch local, which `give_back` frees.
    pub fn take(&mut self, val: Val) -> u32 {
        let free = match val {
            Val::I32 => self.free_i32.pop(),
            Val::I64 => self.free_i64.pop(),
            _ => None,
        };
        match free {
            Some(local) => local,
            None => self.new_local(val),
        }
    }

    pub fn give_back(&mut self, val: Val, local: u32) {
        match val {
            Val::I32 => self.free_i32.push(local),
            Val::I64 => self.free_i64.push(local),
            _ => {}
        }
    }

    pub fn frame_space(&mut self, size: u64, align: u64) -> u64 {
        let align = align.max(1);
        if align > self.frame_align {
            self.frame_align = align;
        }
        let offset = self.frame_size.next_multiple_of(align);
        self.frame_size = offset + size.max(1);
        offset
    }

    fn new_home(&mut self, info: Info) -> Home {
        match info.kind {
            Kind::Zero => Home::Nowhere,
            Kind::Word(scalar) => Home::Local(self.new_local(scalar.val())),
            Kind::Memory => Home::Frame(self.frame_space(info.size, info.align)),
        }
    }

    pub fn slot(&self, local: Local) -> R<Slot> {
        match self.slots.get(local as usize) {
            Some(slot) => Ok(*slot),
            None => Err(String::from("a local is out of range")),
        }
    }

    pub fn concrete(&self, ty: Ty) -> R<Concrete> {
        resolve(&self.env, ty)
    }

    pub fn lookup(&self, index: u32) -> R<Concrete> {
        match self.env.lookup(index) {
            Ok(found) => Ok(found),
            Err(error) => Err(format!("a term has no value ({error:?})")),
        }
    }

    pub fn push_frame_address(&mut self, offset: u64) {
        self.code.local_get(self.fp);
        if offset != 0 {
            self.code.u32_const(offset as u32);
            self.code.op(emit::I32_ADD);
        }
    }

    /// Pushes the address of a local that is in memory.
    pub fn push_home(&mut self, local: Local) -> R<()> {
        match self.slot(local)?.home {
            Home::Frame(offset) => self.push_frame_address(offset),
            Home::Borrowed(pointer) => self.code.local_get(pointer),
            _ => return Err(String::from("a local isn't in memory")),
        }
        Ok(())
    }

    /// Copies bytes from the address on top of the stack to the one below it.
    pub fn copy_bytes(&mut self, size: u64) {
        match size {
            1 => {
                self.code.memory(emit::I32_LOAD8_U, 0);
                self.code.memory(emit::I32_STORE8, 0);
            }
            2 => {
                self.code.memory(emit::I32_LOAD16_U, 0);
                self.code.memory(emit::I32_STORE16, 0);
            }
            4 => {
                self.code.memory(emit::I32_LOAD, 0);
                self.code.memory(emit::I32_STORE, 0);
            }
            8 => {
                self.code.memory(emit::I64_LOAD, 0);
                self.code.memory(emit::I64_STORE, 0);
            }
            _ => {
                self.code.u32_const(size as u32);
                self.code.memory_copy();
            }
        }
    }

    pub fn abort(&mut self, kind: AbortKind) {
        let status = match kind {
            AbortKind::UserAbort => PANICKED,
            _ => OVERFLOWED,
        };
        self.code.i32_const(status);
        self.code.call(PROC_EXIT);
        self.code.op(emit::UNREACHABLE);
    }

    /// Code that aborts, for an operation that isn't supported. The message says why.
    pub fn unsupported(&mut self, what: &str) {
        self.cx.notes.push(String::from(what));
        self.abort(AbortKind::TypeOverflow);
    }

    // ---- Loads and stores of scalars

    pub fn load_scalar(&mut self, scalar: Scalar, offset: u64) {
        let opcode = match scalar {
            Scalar::Bool | Scalar::Int(IntTy::U8) => emit::I32_LOAD8_U,
            Scalar::Int(IntTy::I8) => emit::I32_LOAD8_S,
            Scalar::Int(IntTy::U16) => emit::I32_LOAD16_U,
            Scalar::Int(IntTy::I16) => emit::I32_LOAD16_S,
            Scalar::Int(IntTy::U32) | Scalar::Int(IntTy::I32) => emit::I32_LOAD,
            Scalar::Int(_) | Scalar::Pointer => emit::I64_LOAD,
            Scalar::F32 => emit::F32_LOAD,
            Scalar::F64 => emit::F64_LOAD,
        };
        self.code.memory(opcode, offset);
    }

    pub fn store_scalar(&mut self, scalar: Scalar, offset: u64) {
        let opcode = match scalar.val() {
            Val::I32 => match scalar.size() {
                1 => emit::I32_STORE8,
                2 => emit::I32_STORE16,
                _ => emit::I32_STORE,
            },
            Val::I64 => emit::I64_STORE,
            Val::F32 => emit::F32_STORE,
            Val::F64 => emit::F64_STORE,
        };
        self.code.memory(opcode, offset);
    }

    // ---- Operands

    pub fn operand_type(&self, operand: Operand) -> R<Concrete> {
        let ty = self.whole_type(operand)?;
        if self.lane.is_some()
            && let View::Simd(lane, _) = self.cx.types.view(ty)
        {
            // In a lane, a vector is that lane of it.
            return Ok(lane);
        }
        Ok(ty)
    }

    fn whole_type(&self, operand: Operand) -> R<Concrete> {
        match operand {
            Operand::Copy(local) => Ok(self.slot(local)?.ty),
            Operand::Constant(ty, _) | Operand::WideConstant(ty, _) => self.concrete(ty),
        }
    }

    pub fn operand_info(&mut self, operand: Operand) -> R<(Concrete, Info)> {
        let ty = self.operand_type(operand)?;
        Ok((ty, self.cx.info(ty)?))
    }

    pub fn push_constant(&mut self, scalar: Scalar, bits: u128) {
        match scalar {
            Scalar::Bool => self.code.i32_const((bits & 1) as i32),
            Scalar::Int(ty) => match ty {
                IntTy::U8 => self.code.i32_const(bits as u8 as i32),
                IntTy::I8 => self.code.i32_const(bits as u8 as i8 as i32),
                IntTy::U16 => self.code.i32_const(bits as u16 as i32),
                IntTy::I16 => self.code.i32_const(bits as u16 as i16 as i32),
                IntTy::U32 | IntTy::I32 => self.code.u32_const(bits as u32),
                _ => self.code.u64_const(bits as u64),
            },
            Scalar::Pointer => self.code.u64_const(bits as u64),
            Scalar::F32 => self.code.f32_const(bits as u32),
            Scalar::F64 => self.code.f64_const(bits as u64),
        }
    }

    /// Pushes a scalar, or the address of a value in memory. A value of no size pushes nothing.
    pub fn push(&mut self, operand: Operand) -> R<(Concrete, Info)> {
        let (ty, info) = self.operand_info(operand)?;
        if let Some(index) = self.lane {
            let whole = self.whole_type(operand)?;
            if let View::Simd(..) = self.cx.types.view(whole) {
                let (Operand::Copy(local), Kind::Word(scalar)) = (operand, info.kind) else {
                    return Err(String::from("a lane is taken from no vector in memory"));
                };
                self.push_home(local)?;
                self.load_scalar(scalar, index * info.size);
                return Ok((ty, info));
            }
        }
        match (operand, info.kind) {
            (_, Kind::Zero) => {}
            (Operand::Copy(local), Kind::Word(_)) => match self.slot(local)?.home {
                Home::Local(wasm_local) => self.code.local_get(wasm_local),
                _ => return Err(String::from("a scalar has no local")),
            },
            (Operand::Copy(local), Kind::Memory) => self.push_home(local)?,
            (Operand::Constant(_, bits), Kind::Word(scalar)) => self.push_constant(scalar, bits as u128),
            (Operand::WideConstant(_, bits), Kind::Word(scalar)) => self.push_constant(scalar, bits),
            (Operand::Constant(_, bits), Kind::Memory) => self.push_wide_constant(info, bits as u128),
            (Operand::WideConstant(_, bits), Kind::Memory) => self.push_wide_constant(info, bits),
        }
        Ok((ty, info))
    }

    /// A constant in memory is a 128-bit integer, or has no value yet.
    fn push_wide_constant(&mut self, info: Info, bits: u128) {
        let offset = self.frame_space(info.size, info.align);
        if info.size == 16 {
            self.push_frame_address(offset);
            self.code.u64_const(bits as u64);
            self.code.memory(emit::I64_STORE, 0);
            self.push_frame_address(offset);
            self.code.u64_const((bits >> 64) as u64);
            self.code.memory(emit::I64_STORE, 8);
        }
        self.push_frame_address(offset);
    }

    /// Pushes an integer, a `bool` or a pointer as an `i64`, extended by its sign.
    pub fn push_as_i64(&mut self, operand: Operand) -> R<()> {
        let (_, info) = self.push(operand)?;
        match info.kind {
            Kind::Word(scalar) => self.widen(scalar),
            Kind::Zero => {
                self.code.i64_const(0);
                Ok(())
            }
            Kind::Memory => {
                // The low half of a 128-bit integer.
                self.code.memory(emit::I64_LOAD, 0);
                Ok(())
            }
        }
    }

    /// Turns the scalar on the stack into an `i64`.
    pub fn widen(&mut self, scalar: Scalar) -> R<()> {
        match scalar.val() {
            Val::I32 if scalar.is_signed() => self.code.op(emit::I64_EXTEND_I32_S),
            Val::I32 => self.code.op(emit::I64_EXTEND_I32_U),
            Val::I64 => {}
            _ => return Err(String::from("a float isn't an integer")),
        }
        Ok(())
    }

    /// Pushes a pointer or a `usize` as an address.
    pub fn push_address(&mut self, operand: Operand) -> R<()> {
        self.push_as_i64(operand)?;
        self.code.op(emit::I32_WRAP_I64);
        Ok(())
    }

    /// Pops a scalar into a local, or does nothing for a local of no size.
    pub fn pop_to(&mut self, target: Local) -> R<()> {
        match self.slot(target)?.home {
            Home::Local(wasm_local) => self.code.local_set(wasm_local),
            Home::Nowhere => {}
            _ => return Err(String::from("a value in memory can't be popped")),
        }
        Ok(())
    }

    // ---- Places

    /// Pushes a place's address, less the offset that it returns with the place's type.
    pub fn push_place(&mut self, place: &Place<'_>) -> R<(Concrete, u64)> {
        self.push_address(place.pointer)?;
        let mut ty = self.concrete(place.ty)?;
        let mut offset = 0u64;
        for projection in place.projections.clone() {
            match projection {
                Projection::Field(variant, index) => {
                    let (more, field) = self.cx.field(ty, variant, index as u64)?;
                    offset += more;
                    ty = field;
                }
                Projection::Element(index) => {
                    let (_, element) = self.cx.field(ty, 0, 0)?;
                    let size = self.cx.info(element)?.size;
                    self.scaled(index, size)?;
                    ty = element;
                }
                Projection::Further(count) => {
                    let size = self.cx.info(ty)?.size;
                    self.scaled(count, size)?;
                }
                Projection::Unaligned => {}
            }
        }
        if offset >= 1 << 31 {
            self.code.u32_const(offset as u32);
            self.code.op(emit::I32_ADD);
            offset = 0;
        }
        Ok((ty, offset))
    }

    /// Adds a count of elements to the address on the stack.
    fn scaled(&mut self, count: Operand, size: u64) -> R<()> {
        if let Operand::Constant(_, bits) = count {
            let bytes = bits.wrapping_mul(size);
            if bytes != 0 {
                self.code.u32_const(bytes as u32);
                self.code.op(emit::I32_ADD);
            }
            return Ok(());
        }
        self.push_address(count)?;
        if size != 1 {
            self.code.u32_const(size as u32);
            self.code.op(emit::I32_MUL);
        }
        self.code.op(emit::I32_ADD);
        Ok(())
    }

    /// Pushes a place's whole address.
    pub fn push_place_address(&mut self, place: &Place<'_>) -> R<Concrete> {
        let (ty, offset) = self.push_place(place)?;
        if offset != 0 {
            self.code.u32_const(offset as u32);
            self.code.op(emit::I32_ADD);
        }
        Ok(ty)
    }

    // ---- Generic arguments and tables

    pub fn generic(&mut self, argument: GenericArg) -> R<Generic> {
        match argument {
            GenericArg::Known(index) => Ok(Generic::Known(self.lookup(index)?)),
            GenericArg::FromTable(table) => {
                self.push_as_i64(table)?;
                Ok(Generic::OnStack)
            }
            GenericArg::TablePart(table, index) => {
                self.push_address(table)?;
                self.code.memory(emit::I64_LOAD, 16 * index as u64 + 8);
                Ok(Generic::OnStack)
            }
        }
    }

    /// Pushes the address of a generic argument's table, as an `i64`.
    pub fn push_table(&mut self, argument: GenericArg) -> R<()> {
        if let Generic::Known(term) = self.generic(argument)? {
            let address = self.cx.table_of(term)?;
            self.code.u64_const(address);
        }
        Ok(())
    }

    fn known(&self, arguments: &List<'_, GenericArg>) -> R<Vec<Concrete>> {
        let mut known = Vec::new();
        for argument in arguments.clone() {
            let GenericArg::Known(index) = argument else {
                return Err(String::from("a generic argument isn't known until the program runs"));
            };
            known.push(self.lookup(index)?);
        }
        Ok(known)
    }

    /// A method of a witness that is known now.
    pub fn method_of(&mut self, witness: Concrete, trait_id: ItemId, index: u32) -> R<Callee> {
        match self.cx.types.method(witness, trait_id, index) {
            Ok((id, arguments)) => Ok(Callee { id, arguments }),
            Err(error) => Err(format!("a witness lacks a method ({error:?})")),
        }
    }

    /// The function that a reference names, if that is known now.
    pub fn static_callee(&mut self, target: &FunctionRef<'_>) -> R<Option<Callee>> {
        match target {
            FunctionRef::Function(id, arguments) => Ok(Some(Callee {
                id: *id,
                arguments: self.known(arguments)?,
            })),
            FunctionRef::Method(GenericArg::Known(index), trait_id, method, arguments) => {
                let witness = self.lookup(*index)?;
                let mut callee = self.method_of(witness, *trait_id, *method)?;
                callee.arguments.extend_from_slice(&self.known(arguments)?);
                Ok(Some(callee))
            }
            _ => Ok(None),
        }
    }

    /// Pushes a function pointer, as an `i64`.
    pub fn push_function_pointer(&mut self, target: &FunctionRef<'_>) -> R<()> {
        if let Some(callee) = self.static_callee(target)? {
            let own = request(self.cx, callee)?;
            let pointer = self.cx.function_pointer(own);
            self.code.u64_const(pointer);
            return Ok(());
        }
        match target {
            FunctionRef::Method(source, trait_id, index, arguments) if arguments.len() != 0 => {
                // A table has no pointer to a method at these generic arguments. The table is one
                // of those that the program has for the trait, so it is compared with each, and
                // each has its own instance of the method.
                let extra = self.known(arguments)?;
                let candidates = self.cx.witnesses_of(*trait_id);
                self.cx.opened.push((*trait_id, candidates.len()));
                let table = self.take(Val::I64);
                self.generic(*source)?;
                self.code.local_set(table);
                let mut opened = 0;
                for (witness, at) in candidates.iter() {
                    let Ok(mut callee) = self.method_of(*witness, *trait_id, *index) else {
                        continue;
                    };
                    callee.arguments.extend_from_slice(&extra);
                    let Ok(own) = request(self.cx, callee) else {
                        continue;
                    };
                    let pointer = self.cx.function_pointer(own);
                    self.code.local_get(table);
                    self.code.u64_const(*at);
                    self.code.op(emit::I64_EQ);
                    self.code.if_with(Val::I64);
                    self.code.u64_const(pointer);
                    self.code.else_();
                    opened += 1;
                }
                self.abort(AbortKind::TypeOverflow);
                self.code.i64_const(0);
                for _ in 0..opened {
                    self.code.end();
                }
                self.give_back(Val::I64, table);
            }
            FunctionRef::Method(source, _, index, _) => {
                self.generic(*source)?;
                self.code.op(emit::I32_WRAP_I64);
                self.code.memory(emit::I64_LOAD, 16 * *index as u64);
            }
            FunctionRef::Indirect(source) => self.push_as_i64(*source)?,
            _ => return Err(String::from("C function pointers aren't supported")),
        }
        Ok(())
    }

    // ---- Statements

    pub fn body(&mut self, body: Body<'_>) -> R<()> {
        let Some(seek) = self.seek else {
            for statement in body {
                self.statement(statement)?;
            }
            return Ok(());
        };
        if labels_of(&body).is_empty() {
            // Nothing is on its way to a label in here.
            for statement in body {
                self.statement(statement)?;
            }
            return Ok(());
        }
        // Statements without a label run only once the label is reached, and they are together in
        // an `if`. One with a label runs then too, and also on the way to a label of its own.
        let mut is_open = false;
        for statement in body {
            let mut own = Vec::new();
            labels_in(&statement, &mut own);
            if let Statement::Label(label) = statement {
                if is_open {
                    self.code.end();
                    self.depth -= 1;
                    is_open = false;
                }
                self.code.local_get(seek);
                self.code.u64_const(label as u64);
                self.code.op(emit::I64_EQ);
                self.code.if_();
                self.code.u64_const(u64::MAX);
                self.code.local_set(seek);
                self.code.end();
                continue;
            }
            if own.is_empty() {
                if !is_open {
                    self.push_arrived(seek);
                    self.code.if_();
                    self.depth += 1;
                    is_open = true;
                }
                self.statement(statement)?;
                continue;
            }
            if is_open {
                self.code.end();
                self.depth -= 1;
                is_open = false;
            }
            self.push_arrived(seek);
            self.push_seeks(seek, &own);
            self.code.op(emit::I32_OR);
            self.code.if_();
            self.depth += 1;
            self.statement(statement)?;
            self.depth -= 1;
            self.code.end();
        }
        if is_open {
            self.code.end();
            self.depth -= 1;
        }
        Ok(())
    }

    /// Pushes whether a coroutine is at the label that it went on from, and so runs as usual.
    fn push_arrived(&mut self, seek: u32) {
        self.code.local_get(seek);
        self.code.u64_const(u64::MAX);
        self.code.op(emit::I64_EQ);
    }

    /// Pushes whether a coroutine is on its way to one of some labels.
    fn push_seeks(&mut self, seek: u32, labels: &[u32]) {
        self.code.i32_const(0);
        for label in labels {
            self.code.local_get(seek);
            self.code.u64_const(*label as u64);
            self.code.op(emit::I64_EQ);
            self.code.op(emit::I32_OR);
        }
    }

    fn statement(&mut self, statement: Statement<'_>) -> R<()> {
        match statement {
            Statement::Assign(target, rvalue) => self.assign(target, &rvalue),
            Statement::Store(place, source) => self.store(&place, source),
            Statement::Vector(target, op) => self.vector(target, &op),
            Statement::Bulk(target, op, sources) => self.bulk(target, op, sources),
            Statement::Call(target, name, arguments) => self.call(target, &name, arguments),
            Statement::ReadConstant(target, source, trait_id, index) => {
                self.read_constant(target, source, trait_id, index)
            }
            Statement::WithStorage(target, ty, body) => {
                let info = self.cx.info(self.concrete(ty)?)?;
                let offset = self.frame_space(info.size, info.align);
                self.push_frame_address(offset);
                self.code.op(emit::I64_EXTEND_I32_U);
                self.pop_to(target)?;
                self.body(body)
            }
            Statement::WithWitness(table, trait_id, terms, variables, body) => {
                self.with_witness(table, trait_id, terms, variables, body)
            }
            Statement::Cond(condition, on_true, on_false) => {
                self.push(condition)?;
                if let Some(seek) = self.seek {
                    // On the way to a label, the side with the label is the one to take.
                    let (in_true, in_false) = (labels_of(&on_true), labels_of(&on_false));
                    if !in_true.is_empty() || !in_false.is_empty() {
                        let taken = self.take(Val::I32);
                        self.code.local_set(taken);
                        self.push_seeks(seek, &in_true);
                        self.code.local_get(taken);
                        self.push_seeks(seek, &in_true);
                        self.push_seeks(seek, &in_false);
                        self.code.op(emit::I32_OR);
                        self.code.op(emit::SELECT);
                        self.give_back(Val::I32, taken);
                    }
                }
                self.code.if_();
                self.depth += 1;
                self.body(on_true)?;
                if !on_false.is_empty() {
                    self.code.else_();
                    self.body(on_false)?;
                }
                self.code.end();
                self.depth -= 1;
                Ok(())
            }
            Statement::Switch(source, arms, otherwise) => self.switch(source, arms, otherwise),
            Statement::Block(body) => {
                self.code.block();
                self.depth += 1;
                self.labels.push(self.depth);
                self.body(body)?;
                self.labels.pop();
                self.depth -= 1;
                self.code.end();
                Ok(())
            }
            Statement::Loop(body) => {
                self.code.loop_();
                self.depth += 1;
                self.labels.push(self.depth);
                self.body(body)?;
                self.code.br(0);
                self.labels.pop();
                self.depth -= 1;
                self.code.end();
                Ok(())
            }
            Statement::Exit(depth) => {
                let count = self.labels.len();
                if depth as usize >= count {
                    return Err(String::from("an exit leaves no block"));
                }
                let label = self.labels[count - 1 - depth as usize];
                self.code.br(self.depth - label);
                Ok(())
            }
            Statement::Return(source) => self.return_value(source),
            Statement::Label(_) => Ok(()),
            Statement::Abort(kind) => {
                self.abort(kind);
                Ok(())
            }
            Statement::Unreachable => {
                self.code.op(emit::UNREACHABLE);
                Ok(())
            }
        }
    }

    fn return_value(&mut self, source: Operand) -> R<()> {
        match self.result_info.kind {
            Kind::Zero => {}
            Kind::Word(_) => {
                self.push(source)?;
            }
            Kind::Memory => {
                let Some(pointer) = self.result_pointer else {
                    return Err(String::from("a result has nowhere to go"));
                };
                self.code.local_get(pointer);
                self.push(source)?;
                self.copy_bytes(self.result_info.size);
            }
        }
        let _ = self.result;
        self.code.local_get(self.saved_sp);
        self.code.global_set(0);
        self.code.op(emit::RETURN);
        Ok(())
    }

    fn store(&mut self, place: &Place<'_>, source: Operand) -> R<()> {
        let (ty, offset) = self.push_place(place)?;
        let info = self.cx.info(ty)?;
        match info.kind {
            Kind::Zero => self.code.op(emit::DROP),
            Kind::Word(scalar) => {
                self.push(source)?;
                self.store_scalar(scalar, offset);
            }
            Kind::Memory => {
                if offset != 0 {
                    self.code.u32_const(offset as u32);
                    self.code.op(emit::I32_ADD);
                }
                self.push(source)?;
                self.copy_bytes(info.size);
            }
        }
        Ok(())
    }

    /// The bits that a key has in a local of this scalar.
    fn push_key(&mut self, scalar: Scalar, key: u128) {
        self.push_constant(scalar, key);
    }

    fn switch(&mut self, source: Operand, arms: List<'_, Arm<'_>>, otherwise: Body<'_>) -> R<()> {
        let (_, info) = self.operand_info(source)?;
        let count = arms.len() as u32;
        self.code.block();
        self.code.block();
        for _ in 0..count {
            self.code.block();
        }
        if let Some(seek) = self.seek {
            // On the way to a label, the arm with the label is the one to take.
            let mut index = 0;
            for Arm { keys: _, body } in arms.clone() {
                let inside = labels_of(&body);
                if !inside.is_empty() {
                    self.push_seeks(seek, &inside);
                    self.code.br_if(index);
                }
                index += 1;
            }
            let inside = labels_of(&otherwise);
            if !inside.is_empty() {
                self.push_seeks(seek, &inside);
                self.code.br_if(count);
            }
        }
        match info.kind {
            Kind::Word(scalar) => {
                let val = scalar.val();
                let scratch = self.take(val);
                self.push(source)?;
                self.code.local_set(scratch);
                let mut index = 0;
                for Arm { keys, body: _ } in arms.clone() {
                    for key in keys {
                        self.code.local_get(scratch);
                        self.push_key(scalar, key);
                        self.code.op(if val == Val::I32 { emit::I32_EQ } else { emit::I64_EQ });
                        self.code.br_if(index);
                    }
                    index += 1;
                }
                self.give_back(val, scratch);
            }
            Kind::Memory => {
                let scratch = self.take(Val::I32);
                self.push(source)?;
                self.code.local_set(scratch);
                let mut index = 0;
                for Arm { keys, body: _ } in arms.clone() {
                    for key in keys {
                        self.code.local_get(scratch);
                        self.code.memory(emit::I64_LOAD, 0);
                        self.code.u64_const(key as u64);
                        self.code.op(emit::I64_EQ);
                        self.code.local_get(scratch);
                        self.code.memory(emit::I64_LOAD, 8);
                        self.code.u64_const((key >> 64) as u64);
                        self.code.op(emit::I64_EQ);
                        self.code.op(emit::I32_AND);
                        self.code.br_if(index);
                    }
                    index += 1;
                }
                self.give_back(Val::I32, scratch);
            }
            Kind::Zero => return Err(String::from("a switch is on no value")),
        }
        self.code.br(count);
        let mut index = 0;
        for Arm { keys: _, body } in arms {
            self.code.end();
            let inside = count - 1 - index + 2;
            self.depth += inside;
            self.body(body)?;
            self.depth -= inside;
            self.code.br(inside - 1);
            index += 1;
        }
        self.code.end();
        self.depth += 1;
        self.body(otherwise)?;
        self.depth -= 1;
        self.code.end();
        Ok(())
    }

    // ---- Calls

    /// Whether an operand is this local, whose home a result would overwrite.
    fn mentions(target: Local, operands: &List<'_, Operand>) -> bool {
        for operand in operands.clone() {
            if let Operand::Copy(local) = operand
                && local == target
            {
                return true;
            }
        }
        false
    }

    /// Pushes where a result in memory goes. If the operands include the target, that is a
    /// temporary, whose offset this returns for `finish_result`.
    pub fn begin_result(&mut self, target: Local, aliased: bool) -> R<Option<u64>> {
        let slot = self.slot(target)?;
        if aliased {
            let offset = self.frame_space(slot.info.size, slot.info.align);
            self.push_frame_address(offset);
            return Ok(Some(offset));
        }
        self.push_home(target)?;
        Ok(None)
    }

    pub fn finish_result(&mut self, target: Local, temporary: Option<u64>) -> R<()> {
        if let Some(offset) = temporary {
            let size = self.slot(target)?.info.size;
            self.push_home(target)?;
            self.push_frame_address(offset);
            self.copy_bytes(size);
        }
        Ok(())
    }

    fn call(&mut self, target: Local, name: &FunctionRef<'_>, arguments: List<'_, Operand>) -> R<()> {
        let slot = self.slot(target)?;
        let temporary = if slot.info.kind == Kind::Memory {
            self.begin_result(target, Self::mentions(target, &arguments))?
        } else {
            None
        };
        let mut infos = Vec::new();
        for argument in arguments.clone() {
            let (_, info) = self.push(argument)?;
            infos.push(info);
        }
        match self.static_callee(name)? {
            Some(callee) => match request(self.cx, callee) {
                Ok(own) => {
                    let index = self.cx.wasm_index(own);
                    self.code.call(index);
                }
                Err(reason) => {
                    self.unsupported(&reason);
                    return Ok(());
                }
            },
            None => {
                self.push_function_pointer(name)?;
                self.code.op(emit::I32_WRAP_I64);
                let signature = self.cx.signature(signature_of(&infos, slot.info));
                self.code.call_indirect(signature);
            }
        }
        match slot.info.kind {
            Kind::Word(_) => self.pop_to(target)?,
            _ => {}
        }
        self.finish_result(target, temporary)
    }

    /// Calls one of the support crate's functions. Its arguments are on the stack.
    pub fn call_support(&mut self, name: &str) -> R<()> {
        let own = support(self.cx, name)?;
        let index = self.cx.wasm_index(own);
        self.code.call(index);
        Ok(())
    }

    fn bulk(&mut self, target: Local, op: BulkOp, sources: List<'_, Operand>) -> R<()> {
        let mut operands = Vec::new();
        for source in sources {
            operands.push(source);
        }
        if operands.len() != 3 {
            return Err(String::from("an operation on bytes has the wrong operands"));
        }
        match op {
            BulkOp::CopyBytes | BulkOp::CopyNonoverlapping => {
                self.push_address(operands[0])?;
                self.push_address(operands[1])?;
                self.push_address(operands[2])?;
                self.code.memory_copy();
            }
            BulkOp::FillBytes => {
                self.push_address(operands[0])?;
                self.push_address(operands[1])?;
                self.push_address(operands[2])?;
                self.code.memory_fill();
            }
            BulkOp::CompareBytes => {
                self.push_as_i64(operands[0])?;
                self.push_as_i64(operands[1])?;
                self.push_as_i64(operands[2])?;
                self.call_support("compare_bytes")?;
                self.code.op(emit::I32_WRAP_I64);
                self.pop_to(target)?;
            }
        }
        Ok(())
    }

    /// Runs a body with the witness that a table is of. Which one that is isn't known until the
    /// program runs, so this has the body once for each witness of the trait that the program has a
    /// table of, and picks by the table's address.
    fn with_witness<'t>(
        &mut self,
        table: Operand,
        trait_id: ItemId,
        terms: List<'t, Term<'t>>,
        variables: List<'_, Ty>,
        body: Body<'_>,
    ) -> R<()> {
        let candidates = self.cx.witnesses_of(trait_id);
        self.cx.opened.push((trait_id, candidates.len()));
        let address = self.take(Val::I64);
        self.push_as_i64(table)?;
        self.code.local_set(address);
        let mut known = Vec::new();
        for index in 0..self.env.len() {
            known.push(self.lookup(index)?);
        }
        let slot_count = self.slots.len();
        let depth = self.depth;
        let (mut failures, mut last_failure) = (0, String::new());
        for (witness, at) in candidates.iter() {
            self.code.local_get(address);
            self.code.u64_const(*at);
            self.code.op(emit::I64_EQ);
            self.code.if_();
            self.depth += 1;
            let (code_size, label_count, inner_depth) = (self.code.bytes.len(), self.labels.len(), self.depth);
            let mut arguments = known.clone();
            arguments.push(*witness);
            let done = self.open(&arguments, terms.clone(), variables.clone(), body.clone());
            self.slots.truncate(slot_count);
            if done.is_err() {
                // The list has every impl of the trait, at any arguments. The body has no meaning
                // for one whose arguments aren't this `dyn`'s, and no such table can come here.
                self.code.bytes.truncate(code_size);
                self.labels.truncate(label_count);
                self.depth = inner_depth;
                self.abort(AbortKind::TypeOverflow);
                failures += 1;
                if let Err(reason) = done {
                    last_failure = reason;
                }
            }
            self.code.else_();
        }
        // No other table can be here.
        self.abort(AbortKind::TypeOverflow);
        for _ in candidates.iter() {
            self.code.end();
        }
        if failures > 0 && failures == candidates.len() {
            return Err(last_failure);
        }
        self.depth = depth;
        self.give_back(Val::I64, address);
        Ok(())
    }

    /// Compiles a body with one witness for the opened one.
    fn open<'t>(
        &mut self,
        arguments: &[Concrete],
        terms: List<'t, Term<'t>>,
        variables: List<'_, Ty>,
        body: Body<'_>,
    ) -> R<()> {
        let inner = self.cx.instantiate(
            &Generics {
                parameter_count: arguments.len() as u32,
                terms,
            },
            arguments,
        )?;
        let outer = core::mem::replace(&mut self.env, inner);
        let mut done = Ok(());
        for ty in variables {
            let made = match self.concrete(ty) {
                Ok(ty) => match self.cx.info(ty) {
                    Ok(info) => Ok((ty, info)),
                    Err(reason) => Err(reason),
                },
                Err(reason) => Err(reason),
            };
            match made {
                Ok((ty, info)) => {
                    let home = self.new_home(info);
                    self.slots.push(Slot { ty, info, home });
                }
                Err(reason) => {
                    done = Err(reason);
                    break;
                }
            }
        }
        if done.is_ok() {
            done = self.body(body);
        }
        self.env = outer;
        done
    }

    fn read_constant(&mut self, target: Local, source: GenericArg, trait_id: ItemId, index: u32) -> R<()> {
        let GenericArg::Known(term) = source else {
            self.unsupported("a constant of a `dyn`'s witness isn't supported yet");
            return Ok(());
        };
        let (mut witness, mut trait_id, mut index) = (self.lookup(term)?, trait_id, index);
        loop {
            let View::Witness(id) = self.cx.types.view(witness) else {
                return Err(String::from("a constant's owner is no witness"));
            };
            let Some(Declaration::Impl(found)) = self.cx.types.declaration(id) else {
                return Err(String::from("an impl is missing"));
            };
            if found.trait_id != trait_id {
                return Err(String::from("a witness is of another trait"));
            }
            let Some(constant) = found.constants.clone().nth(index as usize) else {
                return Err(String::from("a witness lacks a constant"));
            };
            match constant {
                ImplConstant::InStatic(id) => {
                    let address = self.cx.static_address(id)?;
                    let slot = self.slot(target)?;
                    match slot.info.kind {
                        Kind::Zero => {}
                        Kind::Word(scalar) => {
                            self.code.u32_const(address as u32);
                            self.load_scalar(scalar, 0);
                            self.pop_to(target)?;
                        }
                        Kind::Memory => {
                            self.push_home(target)?;
                            self.code.u32_const(address as u32);
                            self.copy_bytes(slot.info.size);
                        }
                    }
                    return Ok(());
                }
                ImplConstant::Forwarded(parameter, inner_trait, inner_index) => {
                    witness = self.argument_of(witness, parameter)?;
                    trait_id = inner_trait;
                    index = inner_index;
                }
                ImplConstant::ConstParameter(parameter) => {
                    let argument = self.argument_of(witness, parameter)?;
                    let View::Const(number) = self.cx.types.view(argument) else {
                        return Err(String::from("a const argument is no number"));
                    };
                    self.code.u64_const(number);
                    return self.pop_to(target);
                }
            }
        }
    }

    fn argument_of(&mut self, witness: Concrete, parameter: u32) -> R<Concrete> {
        match self.cx.types.argument(witness, parameter) {
            Ok(found) => Ok(found),
            Err(error) => Err(format!("a witness lacks an argument ({error:?})")),
        }
    }

    // ---- Assignments

    fn assign(&mut self, target: Local, rvalue: &Rvalue<'_>) -> R<()> {
        let slot = self.slot(target)?;
        if let Rvalue::Intrinsic(name, sources) = rvalue {
            return self.intrinsic(target, name, sources);
        }
        match slot.info.kind {
            // Nothing else does anything but compute its value.
            Kind::Zero => Ok(()),
            Kind::Word(scalar) => {
                self.word(target, slot.ty, scalar, rvalue)?;
                self.pop_to(target)
            }
            Kind::Memory => self.in_memory(target, slot, rvalue),
        }
    }
}
