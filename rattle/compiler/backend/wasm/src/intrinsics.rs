// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! The intrinsics. A program has one thread, so atomics are plain accesses, a spawn is refused, a
//! wait returns at once and a wake does nothing, all of which the semantics allows.
//!
//! A system call is Linux's, by name. The support crate answers the ones that WASI can, as
//! `wasi::linux_NAME`, and any other gives `ENOSYS`. That crate reaches the host through the names
//! that start with `wasi:` and `wasm:`.

use crate::emit::{self, Signature, Val};
use crate::function::{Fx, signature_of};
use crate::state::{Callee, IMPORTS, Info, Kind, R, SUPPORT_CRATE, Scalar};
use crate::values::Cast;
use base::ItemId;
use layout::{Concrete, View};
use mir::{BinaryOp, IntTy, Intrinsic, List, Local, Mode, Operand, WideOp};

const ENOSYS: i64 = 38;

impl<'c, 'u> Fx<'c, 'u> {
    /// Runs an intrinsic, and writes its value to a local of any kind.
    pub fn intrinsic(&mut self, target: Local, name: &Intrinsic<'_>, sources: &List<'_, Operand>) -> R<()> {
        let mut operands = Vec::new();
        for source in sources.clone() {
            operands.push(source);
        }
        let slot = self.slot(target)?;
        match name {
            Intrinsic::Prefetch | Intrinsic::SpinLoop | Intrinsic::Fence | Intrinsic::Wake => Ok(()),
            Intrinsic::Wait => {
                // Nothing else runs while this waits, so the support crate only checks the word.
                if operands.len() < 2 {
                    return Err(String::from("a wait has the wrong operands"));
                }
                self.push_as_i64(operands[0])?;
                self.push_as_i64(operands[1])?;
                match operands.get(2) {
                    Some(timeout) => {
                        self.push_as_i64(*timeout)?;
                        self.code.i64_const(1);
                    }
                    None => {
                        self.code.i64_const(0);
                        self.code.i64_const(0);
                    }
                }
                self.call_support("wait")?;
                self.code.op(emit::DROP);
                Ok(())
            }
            Intrinsic::Spawn => {
                // The one thread runs the new one's work now, to its end, and then goes on.
                if operands.len() < 2 {
                    return Err(String::from("a spawn has the wrong operands"));
                }
                let signature = self.cx.signature(Signature {
                    params: vec![Val::I64],
                    result: None,
                });
                // The new thread has thread locals of its own, which start as zeros. The ones of
                // this thread are set aside while it runs. With no room for that, no thread starts.
                let (base, size) = (self.cx.stack_top(), self.cx.tls_capacity);
                // Linux has no room for a stack that is larger than this memory can be, and nor
                // is there any here.
                let is_sized = operands.len() > 2;
                if is_sized {
                    self.push_as_i64(operands[2])?;
                    self.code.u64_const(1 << 32);
                    self.code.op(emit::I64_GE_U);
                    self.code.if_with(Val::I32);
                    self.code.i32_const(0);
                    self.code.else_();
                }
                if size == 0 {
                    self.push_as_i64(operands[1])?;
                    self.push_as_i64(operands[0])?;
                    self.code.op(emit::I32_WRAP_I64);
                    self.code.call_indirect(signature);
                    self.code.i32_const(1);
                    if is_sized {
                        self.code.end();
                    }
                    return self.pop_to(target);
                }
                let saved = self.take(Val::I64);
                self.code.u64_const(size);
                self.call_support("map_pages")?;
                self.code.local_tee(saved);
                self.code.op(emit::I64_EQZ);
                self.code.if_with(Val::I32);
                self.code.i32_const(0);
                self.code.else_();
                self.code.local_get(saved);
                self.code.op(emit::I32_WRAP_I64);
                self.code.u32_const(base as u32);
                self.code.u32_const(size as u32);
                self.code.memory_copy();
                self.code.u32_const(base as u32);
                self.code.i32_const(0);
                self.code.u32_const(size as u32);
                self.code.memory_fill();
                self.push_as_i64(operands[1])?;
                self.push_as_i64(operands[0])?;
                self.code.op(emit::I32_WRAP_I64);
                self.code.call_indirect(signature);
                self.code.u32_const(base as u32);
                self.code.local_get(saved);
                self.code.op(emit::I32_WRAP_I64);
                self.code.u32_const(size as u32);
                self.code.memory_copy();
                self.code.local_get(saved);
                self.code.u64_const(size);
                self.call_support("unmap_pages")?;
                self.code.i32_const(1);
                self.code.end();
                if is_sized {
                    self.code.end();
                }
                self.give_back(Val::I64, saved);
                self.pop_to(target)
            }
            Intrinsic::Offset => {
                self.push_as_i64(operands[0])?;
                self.push_as_i64(operands[1])?;
                self.code.op(emit::I64_ADD);
                self.pop_to(target)
            }
            Intrinsic::Distance => {
                self.push_as_i64(operands[0])?;
                self.push_as_i64(operands[1])?;
                self.code.op(emit::I64_SUB);
                self.pop_to(target)
            }
            Intrinsic::Addr | Intrinsic::ExposeProvenance | Intrinsic::WithExposedProvenance => {
                self.push_as_i64(operands[0])?;
                self.pop_to(target)
            }
            Intrinsic::WithAddr => {
                self.push_as_i64(operands[1])?;
                self.pop_to(target)
            }
            Intrinsic::MapPages => self.call_with(target, "map_pages", &operands),
            Intrinsic::UnmapPages => self.call_with(target, "unmap_pages", &operands),
            Intrinsic::RemapPages => self.call_with(target, "remap_pages", &operands),
            Intrinsic::FunnelShl | Intrinsic::FunnelShr => self.funnel(target, name, &operands),
            Intrinsic::Select(_) => self.select(target, slot.info, &operands),
            Intrinsic::BlackBox(_) => self.copy_value(target, slot.info, operands[0]),
            Intrinsic::Repeat(_) => self.repeat(target, slot.ty, slot.info, operands[0]),
            Intrinsic::Transmute(..) => self.transmute(target, slot.info, operands[0]),
            Intrinsic::Wide(op, _) => self.wide_op(target, *op, slot.ty, &operands),
            Intrinsic::AtomicLoad(..)
            | Intrinsic::AtomicStore(..)
            | Intrinsic::Swap(..)
            | Intrinsic::CompareExchange(..)
            | Intrinsic::Fetch(..) => self.atomic(target, name, &operands),
            Intrinsic::SystemCall(call) => {
                let Ok(text) = std::str::from_utf8(call.name()) else {
                    return Err(String::from("a system call's name isn't text"));
                };
                self.system_call(target, text, &operands)
            }
        }
    }

    /// Calls a support function with these operands as `i64`s, and keeps its result if it has one.
    fn call_with(&mut self, target: Local, name: &str, operands: &[Operand]) -> R<()> {
        for operand in operands {
            self.push_as_i64(*operand)?;
        }
        self.call_support(name)?;
        self.pop_to(target)
    }

    fn copy_value(&mut self, target: Local, info: Info, source: Operand) -> R<()> {
        match info.kind {
            Kind::Zero => Ok(()),
            Kind::Word(_) => {
                self.push(source)?;
                self.pop_to(target)
            }
            Kind::Memory => {
                if let Operand::Copy(local) = source
                    && local == target
                {
                    return Ok(());
                }
                self.push_home(target)?;
                self.push(source)?;
                self.copy_bytes(info.size);
                Ok(())
            }
        }
    }

    fn select(&mut self, target: Local, info: Info, operands: &[Operand]) -> R<()> {
        if operands.len() != 3 {
            return Err(String::from("a selection has the wrong operands"));
        }
        match info.kind {
            Kind::Zero => Ok(()),
            Kind::Word(_) => {
                self.push(operands[1])?;
                self.push(operands[2])?;
                self.push(operands[0])?;
                self.code.op(emit::SELECT);
                self.pop_to(target)
            }
            Kind::Memory => {
                // The chosen bytes go through a temporary, since the target may be either operand.
                let offset = self.frame_space(info.size, info.align);
                self.push_frame_address(offset);
                self.push(operands[1])?;
                self.push(operands[2])?;
                self.push(operands[0])?;
                self.code.op(emit::SELECT);
                self.copy_bytes(info.size);
                self.push_home(target)?;
                self.push_frame_address(offset);
                self.copy_bytes(info.size);
                Ok(())
            }
        }
    }

    fn repeat(&mut self, target: Local, ty: Concrete, info: Info, source: Operand) -> R<()> {
        let View::Array(element, count) = self.cx.types.view(ty) else {
            return Err(String::from("a repetition is no array"));
        };
        let size = self.cx.info(element)?.size;
        if info.kind != Kind::Memory || size == 0 {
            return Ok(());
        }
        let (element_ty, element_info) = self.operand_info(source)?;
        let _ = element_ty;
        // The first element, and then a copy of all so far, which doubles each time.
        self.push_home(target)?;
        match element_info.kind {
            Kind::Word(scalar) => {
                self.push(source)?;
                self.store_scalar(scalar, 0);
            }
            _ => {
                self.push(source)?;
                self.copy_bytes(size);
            }
        }
        let mut done = 1u64;
        while done < count {
            let more = done.min(count - done);
            self.push_home(target)?;
            self.code.u32_const((done * size) as u32);
            self.code.op(emit::I32_ADD);
            self.push_home(target)?;
            self.code.u32_const((more * size) as u32);
            self.code.memory_copy();
            done += more;
        }
        Ok(())
    }

    fn transmute(&mut self, target: Local, to: Info, source: Operand) -> R<()> {
        let (_, from) = self.operand_info(source)?;
        match (from.kind, to.kind) {
            (_, Kind::Zero) => Ok(()),
            (Kind::Zero, _) => Ok(()),
            (Kind::Word(a), Kind::Word(b)) => {
                self.push(source)?;
                match (a.val(), b.val()) {
                    (Val::F32, Val::I32) | (Val::F64, Val::I64) | (Val::I32, Val::F32) | (Val::I64, Val::F64) => {
                        self.convert(Cast::Bits, a, b)?
                    }
                    (x, y) if x == y => self.normalize(b),
                    _ => return Err(String::from("a transmutation changes the size")),
                }
                self.pop_to(target)
            }
            (Kind::Word(a), Kind::Memory) => {
                self.push_home(target)?;
                self.push(source)?;
                self.store_scalar(a, 0);
                Ok(())
            }
            (Kind::Memory, Kind::Word(b)) => {
                self.push(source)?;
                self.load_scalar(b, 0);
                self.pop_to(target)
            }
            (Kind::Memory, Kind::Memory) => self.copy_value(target, to, source),
        }
    }

    fn funnel(&mut self, target: Local, name: &Intrinsic<'_>, operands: &[Operand]) -> R<()> {
        self.push_funnel(name, operands)?;
        self.pop_to(target)
    }

    pub fn push_funnel(&mut self, name: &Intrinsic<'_>, operands: &[Operand]) -> R<()> {
        let (_, info) = self.operand_info(operands[0])?;
        let Kind::Word(scalar) = info.kind else {
            return Err(String::from("a funnel shift of 128 bits isn't supported"));
        };
        self.code.i64_const(matches!(name, Intrinsic::FunnelShl) as i64);
        self.code.i64_const(scalar.bits() as i64);
        for operand in operands {
            self.push_unsigned_i64(*operand)?;
        }
        self.call_support("funnel")?;
        self.convert(Cast::Truncating, Scalar::Int(IntTy::U64), scalar)
    }

    /// Pushes an integer as an `i64` with zeros above its own bits.
    fn push_unsigned_i64(&mut self, operand: Operand) -> R<()> {
        let (_, info) = self.push(operand)?;
        match info.kind {
            Kind::Word(scalar) => {
                if scalar.val() == Val::I32 {
                    if scalar.bits() < 32 {
                        self.code.i32_const(((1u32 << scalar.bits()) - 1) as i32);
                        self.code.op(emit::I32_AND);
                    }
                    self.code.op(emit::I64_EXTEND_I32_U);
                }
                Ok(())
            }
            Kind::Memory => {
                self.code.memory(emit::I64_LOAD, 0);
                Ok(())
            }
            Kind::Zero => Err(String::from("an integer has no size")),
        }
    }

    /// A sum (0), a difference (1) or a product (2) of integers of up to 64 bits, as a word in the
    /// frame, and whether it overflowed, as the next word. A product is of less than 64 bits.
    fn checked(&mut self, code: i64, signed: bool, bits: u32, left: Operand, right: Operand, words: u64) -> R<()> {
        let (a, b, result) = (self.take(Val::I64), self.take(Val::I64), self.take(Val::I64));
        self.push_as_i64(left)?;
        self.code.local_set(a);
        self.push_as_i64(right)?;
        self.code.local_set(b);
        self.push_frame_address(words);
        self.code.local_get(a);
        self.code.local_get(b);
        self.code.op(match code {
            0 => emit::I64_ADD,
            1 => emit::I64_SUB,
            _ => emit::I64_MUL,
        });
        self.code.local_tee(result);
        self.code.memory(emit::I64_STORE, 0);
        self.push_frame_address(words);
        if bits < 64 {
            // The operands are extended, so the result is exact, and it overflowed if its own bits
            // extended aren't all of it.
            self.code.local_get(result);
            if signed {
                self.code.i64_const(64 - bits as i64);
                self.code.op(emit::I64_SHL);
                self.code.i64_const(64 - bits as i64);
                self.code.op(emit::I64_SHR_S);
            } else {
                self.code.u64_const((1u64 << bits) - 1);
                self.code.op(emit::I64_AND);
            }
            self.code.local_get(result);
            self.code.op(emit::I64_NE);
        } else if !signed {
            // A sum that wrapped is less than an operand, and a difference wraps below zero.
            if code == 0 {
                self.code.local_get(result);
                self.code.local_get(a);
            } else {
                self.code.local_get(a);
                self.code.local_get(b);
            }
            self.code.op(emit::I64_LT_U);
        } else {
            // A sum overflows if its sign differs from both operands', and a difference if the
            // operands' signs differ and the result's differs from the first's.
            self.code.local_get(a);
            self.code.local_get(if code == 0 { result } else { b });
            self.code.op(emit::I64_XOR);
            self.code.local_get(if code == 0 { b } else { a });
            self.code.local_get(result);
            self.code.op(emit::I64_XOR);
            self.code.op(emit::I64_AND);
            self.code.i64_const(0);
            self.code.op(emit::I64_LT_S);
        }
        self.code.op(emit::I64_EXTEND_I32_U);
        self.code.memory(emit::I64_STORE, 8);
        self.give_back(Val::I64, result);
        self.give_back(Val::I64, b);
        self.give_back(Val::I64, a);
        Ok(())
    }

    /// Arithmetic with two results, which are the fields of a struct.
    fn wide_op(&mut self, target: Local, op: WideOp, pair: Concrete, operands: &[Operand]) -> R<()> {
        let (_, info) = self.operand_info(operands[0])?;
        let code = match op {
            WideOp::OverflowingAdd => 0,
            WideOp::OverflowingSub => 1,
            WideOp::OverflowingMul => 2,
            WideOp::WideningMul => 3,
            WideOp::WideningCarrylessMul => 4,
        };
        let (first_offset, first) = self.cx.field(pair, 0, 0)?;
        let (second_offset, second) = self.cx.field(pair, 0, 1)?;
        let first_info = self.cx.info(first)?;
        let second_info = self.cx.info(second)?;
        // The support crate writes both results as words, which are then stored as the fields' types.
        let words = self.frame_space(48, 8);
        let (signed, bits) = match info.kind {
            Kind::Word(scalar) => (scalar.is_signed(), scalar.bits()),
            Kind::Memory => (self.cx.is_wide_int(self.operand_type(operands[0])?) == Some(true), 128),
            Kind::Zero => return Err(String::from("an integer has no size")),
        };
        self.code.i64_const(code);
        self.code.i64_const(signed as i64);
        self.code.i64_const(bits as i64);
        if bits == 128 {
            if operands.len() > 3 {
                return Err(String::from("a wide product of 128 bits with addends isn't supported"));
            }
            self.push_halves(operands[0])?;
            self.push_halves(operands[1])?;
            match operands.get(2) {
                Some(carry) => self.push_as_i64(*carry)?,
                None => self.code.i64_const(0),
            }
            self.push_frame_address(words);
            self.code.op(emit::I64_EXTEND_I32_U);
            self.call_support("wide_pair128")?;
        } else if operands.len() == 2 && code <= 2 && (bits < 64 || code != 2) {
            // The usual checked arithmetic, which is worth its own instructions. The three
            // constants that the support crate would take aren't needed.
            self.code.op(emit::DROP);
            self.code.op(emit::DROP);
            self.code.op(emit::DROP);
            self.checked(code, signed, bits, operands[0], operands[1], words)?;
        } else {
            for index in 0..4 {
                match operands.get(index) {
                    Some(operand) => self.push_as_i64(*operand)?,
                    None => self.code.i64_const(0),
                }
            }
            self.push_frame_address(words);
            self.code.op(emit::I64_EXTEND_I32_U);
            self.call_support("wide_pair")?;
        }
        let second_at = if bits == 128 { 16 } else { 8 };
        for (offset, field, at) in [(first_offset, first_info, 0), (second_offset, second_info, second_at)] {
            match field.kind {
                Kind::Zero => {}
                Kind::Word(scalar) => {
                    self.push_home(target)?;
                    self.push_frame_address(words);
                    self.code.memory(emit::I64_LOAD, at);
                    self.convert(Cast::Truncating, Scalar::Int(IntTy::U64), scalar)?;
                    self.store_scalar(scalar, offset);
                }
                Kind::Memory => {
                    self.push_home(target)?;
                    self.code.u32_const(offset as u32);
                    self.code.op(emit::I32_ADD);
                    self.push_frame_address(words + at);
                    self.copy_bytes(field.size);
                }
            }
        }
        Ok(())
    }

    fn atomic(&mut self, target: Local, name: &Intrinsic<'_>, operands: &[Operand]) -> R<()> {
        let ty = match name {
            Intrinsic::AtomicLoad(_, ty)
            | Intrinsic::AtomicStore(_, ty)
            | Intrinsic::Swap(_, ty)
            | Intrinsic::CompareExchange(_, ty)
            | Intrinsic::Fetch(_, _, ty) => self.concrete(*ty)?,
            _ => return Err(String::from("an intrinsic is no atomic")),
        };
        let Kind::Word(scalar) = self.cx.info(ty)?.kind else {
            return Err(String::from("an atomic is no scalar"));
        };
        let val = scalar.val();
        let address = self.take(Val::I32);
        self.push_address(operands[0])?;
        self.code.local_set(address);
        match name {
            Intrinsic::AtomicLoad(..) => {
                self.code.local_get(address);
                self.load_scalar(scalar, 0);
                self.pop_to(target)?;
            }
            Intrinsic::AtomicStore(..) => {
                self.code.local_get(address);
                self.push(operands[1])?;
                self.store_scalar(scalar, 0);
            }
            Intrinsic::Swap(..) => {
                let old = self.new_local(val);
                self.code.local_get(address);
                self.load_scalar(scalar, 0);
                self.code.local_set(old);
                self.code.local_get(address);
                self.push(operands[1])?;
                self.store_scalar(scalar, 0);
                self.code.local_get(old);
                self.pop_to(target)?;
            }
            Intrinsic::CompareExchange(..) => {
                let old = self.new_local(val);
                self.code.local_get(address);
                self.load_scalar(scalar, 0);
                self.code.local_tee(old);
                self.push(operands[1])?;
                self.code.op(match val {
                    Val::I32 => emit::I32_EQ,
                    Val::I64 => emit::I64_EQ,
                    Val::F32 => emit::F32_EQ,
                    Val::F64 => emit::F64_EQ,
                });
                self.code.if_();
                self.code.local_get(address);
                self.push(operands[2])?;
                self.store_scalar(scalar, 0);
                self.code.end();
                self.code.local_get(old);
                self.pop_to(target)?;
            }
            Intrinsic::Fetch(op, ..) => {
                let old = self.new_local(val);
                self.code.local_get(address);
                self.load_scalar(scalar, 0);
                self.code.local_set(old);
                self.code.local_get(address);
                self.code.local_get(old);
                self.push(operands[1])?;
                let op = match op {
                    BinaryOp::Add(_) => BinaryOp::Add(Mode::Wrapping),
                    BinaryOp::Sub(_) => BinaryOp::Sub(Mode::Wrapping),
                    other => *other,
                };
                self.int_binary(op, scalar)?;
                self.store_scalar(scalar, 0);
                self.code.local_get(old);
                self.pop_to(target)?;
            }
            _ => {}
        }
        self.give_back(Val::I32, address);
        Ok(())
    }

    fn system_call(&mut self, target: Local, name: &str, operands: &[Operand]) -> R<()> {
        if let Some(import) = name.strip_prefix("wasi:") {
            let Some(index) = IMPORTS.iter().position(|it| it.0 == import) else {
                return Err(format!("`{import}` isn't one of WASI's functions that this target imports"));
            };
            let (_, params, has_result) = IMPORTS[index];
            if params.len() != operands.len() {
                return Err(format!("`{import}` is called with the wrong number of arguments"));
            }
            for (operand, param) in operands.iter().zip(params) {
                self.push_as_i64(*operand)?;
                if *param == Val::I32 {
                    self.code.op(emit::I32_WRAP_I64);
                }
            }
            let import = self.cx.import(index)?;
            self.code.call(import);
            if has_result {
                self.code.op(emit::I64_EXTEND_I32_U);
            } else {
                self.code.op(emit::UNREACHABLE);
                self.code.i64_const(0);
            }
            return self.pop_to(target);
        }
        match name {
            "wasm:memory_grow" => {
                self.push_address(operands[0])?;
                self.code.memory_grow();
                self.code.op(emit::I64_EXTEND_I32_S);
                return self.pop_to(target);
            }
            "wasm:memory_size" => {
                self.code.memory_size();
                self.code.op(emit::I64_EXTEND_I32_U);
                return self.pop_to(target);
            }
            _ => {}
        }
        let support = if name == "report" { String::from("report") } else { format!("linux_{name}") };
        let found = match self.cx.support_id(&support) {
            Some(id) => self.cx.function(id),
            None => None,
        };
        let Some(found) = found else {
            // WASI has no such call.
            if !self.cx.absent.iter().any(|it| it.as_str() == name) {
                self.cx.absent.push(String::from(name));
            }
            self.code.i64_const(-ENOSYS);
            return self.pop_to(target);
        };
        if found.item().get().parameters.len() != operands.len() {
            return Err(format!("`{SUPPORT_CRATE}::{support}` takes another number of arguments than the call"));
        }
        for operand in operands {
            self.push_as_i64(*operand)?;
        }
        self.call_support(&support)?;
        self.pop_to(target)
    }

    /// The type of an indirect call with these arguments. It is here so that the import is used.
    #[allow(dead_code)]
    fn indirect_type(&mut self, parameters: &[Info], result: Info) -> u32 {
        let _ = Callee {
            id: ItemId::root(SUPPORT_CRATE),
            arguments: Vec::new(),
        };
        self.cx.signature(signature_of(parameters, result))
    }
}
