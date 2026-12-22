// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! The values that an assignment computes, but for intrinsics and vectors.
//!
//! An integer of fewer than 32 bits is kept extended in its `i32`: by zeros if it is unsigned, and by
//! its sign otherwise. Strict arithmetic may wrap, since overflow there is undefined.

use crate::emit::{self, Val};
use crate::function::{Fx, Generic, Slot};
use crate::state::{Kind, R, Scalar, scalar_of};
use layout::Concrete;
use mir::{BinaryOp, GenericArg, IntTy, List, Local, Mode, Operand, Place, Rounding, Rvalue, Ty, UnaryOp};

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Cast {
    Exact,
    Truncating,
    Saturating,
    Rounding,
    Bits,
}

/// The least and the greatest value of an integer of fewer than 64 bits, or of `i64`.
fn bounds(ty: IntTy) -> (i64, i64) {
    match ty {
        IntTy::U8 => (0, 0xff),
        IntTy::I8 => (-0x80, 0x7f),
        IntTy::U16 => (0, 0xffff),
        IntTy::I16 => (-0x8000, 0x7fff),
        IntTy::U32 => (0, 0xffff_ffff),
        IntTy::I32 => (-0x8000_0000, 0x7fff_ffff),
        _ => (i64::MIN, i64::MAX),
    }
}

impl<'c, 'u> Fx<'c, 'u> {
    /// The scalar that an operator's type names. A 128-bit integer has none.
    fn scalar(&mut self, ty: Ty) -> R<Option<Scalar>> {
        let concrete = self.concrete(ty)?;
        match self.cx.as_scalar(concrete) {
            Some(found) => Ok(scalar_of(found)),
            None => Err(String::from("an operator's type is no scalar")),
        }
    }

    /// Brings an integer of fewer than 32 bits back into its range.
    pub fn normalize(&mut self, scalar: Scalar) {
        match scalar {
            Scalar::Int(IntTy::U8) => {
                self.code.i32_const(0xff);
                self.code.op(emit::I32_AND);
            }
            Scalar::Int(IntTy::U16) => {
                self.code.i32_const(0xffff);
                self.code.op(emit::I32_AND);
            }
            Scalar::Int(IntTy::I8) => self.code.op(emit::I32_EXTEND8_S),
            Scalar::Int(IntTy::I16) => self.code.op(emit::I32_EXTEND16_S),
            _ => {}
        }
    }

    /// An `i32` opcode, or the same for `i64`.
    fn int_op(&mut self, val: Val, opcode: u8) {
        let shift = if val == Val::I64 { emit::I64_ADD - emit::I32_ADD } else { 0 };
        self.code.op(opcode + shift);
    }

    /// An `i32` comparison, or the same for `i64`.
    fn int_test(&mut self, val: Val, opcode: u8) {
        let shift = if val == Val::I64 { emit::I64_EQ - emit::I32_EQ } else { 0 };
        self.code.op(opcode + shift);
    }

    /// An `f32` opcode, or the same for `f64`.
    fn float_op(&mut self, val: Val, opcode: u8) {
        let shift = if val == Val::F64 { emit::F64_ABS - emit::F32_ABS } else { 0 };
        self.code.op(opcode + shift);
    }

    fn float_test(&mut self, val: Val, opcode: u8) {
        let shift = if val == Val::F64 { emit::F64_EQ - emit::F32_EQ } else { 0 };
        self.code.op(opcode + shift);
    }

    fn int_const(&mut self, val: Val, value: i64) {
        if val == Val::I64 {
            self.code.i64_const(value);
        } else {
            self.code.i32_const(value as i32);
        }
    }

    /// Pushes a scalar value for a local that is a WebAssembly value.
    pub fn word(&mut self, target: Local, ty: Concrete, scalar: Scalar, rvalue: &Rvalue<'_>) -> R<()> {
        let _ = (target, ty);
        match rvalue {
            Rvalue::Operand(source) => {
                self.push(*source)?;
            }
            Rvalue::Unary(op, ty, source) => match self.scalar(*ty)? {
                Some(operand) => self.unary(*op, operand, *source)?,
                None => self.wide_unary_to_word(*op, *ty, *source, scalar)?,
            },
            Rvalue::Binary(op, ty, left, right) => match self.scalar(*ty)? {
                Some(operand) => self.binary(*op, operand, *left, *right)?,
                None => self.wide_compare(*op, *ty, *left, *right)?,
            },
            Rvalue::MulAdd(_, ty, a, b, c) => {
                let Some(operand) = self.scalar(*ty)? else {
                    return Err(String::from("a product and sum is of no float"));
                };
                // WebAssembly has no instruction that rounds once, so the support crate computes it.
                let is_narrow = operand.val() == Val::F32;
                for source in [*a, *b, *c] {
                    self.push(source)?;
                    if is_narrow {
                        self.code.op(emit::I32_REINTERPRET_F32);
                        self.code.op(emit::I64_EXTEND_I32_U);
                    } else {
                        self.code.op(emit::I64_REINTERPRET_F64);
                    }
                }
                if is_narrow {
                    self.call_support("fused32")?;
                    self.code.op(emit::I32_WRAP_I64);
                    self.code.op(emit::F32_REINTERPRET_I32);
                } else {
                    self.call_support("fused64")?;
                    self.code.op(emit::F64_REINTERPRET_I64);
                }
            }
            Rvalue::Cast(from, _, source) => self.cast(Cast::Exact, *from, scalar, *source)?,
            Rvalue::TruncatingCast(from, _, source) => self.cast(Cast::Truncating, *from, scalar, *source)?,
            Rvalue::SaturatingCast(from, _, source) => self.cast(Cast::Saturating, *from, scalar, *source)?,
            Rvalue::RoundingCast(_, from, _, source) => self.cast(Cast::Rounding, *from, scalar, *source)?,
            Rvalue::BitCast(from, _, source) => self.cast(Cast::Bits, *from, scalar, *source)?,
            Rvalue::ChooseBits(_, source) => {
                self.push(*source)?;
            }
            Rvalue::Extract(source, variant, index) => {
                let (ty, info) = self.operand_info(*source)?;
                let (offset, _) = self.cx.field(ty, *variant, *index as u64)?;
                if info.kind != Kind::Memory {
                    return Err(String::from("a field is taken from a scalar"));
                }
                self.push(*source)?;
                self.load_scalar(scalar, offset);
            }
            Rvalue::VariantOf(source) => {
                let (ty, info) = self.operand_info(*source)?;
                if info.kind == Kind::Memory {
                    self.push(*source)?;
                } else {
                    self.code.i32_const(0);
                }
                self.push_variant(ty, 0)?;
            }
            Rvalue::Load(place) => {
                let (_, offset) = self.push_place(place)?;
                self.load_scalar(scalar, offset);
            }
            Rvalue::AddressOf(place) => {
                self.push_place_address(place)?;
                self.code.op(emit::I64_EXTEND_I32_U);
            }
            Rvalue::VariantAt(place) => {
                let (ty, offset) = self.push_place(place)?;
                self.push_variant(ty, offset)?;
            }
            Rvalue::SizeOf(ty) => {
                let concrete = self.concrete(*ty)?;
                let size = self.cx.info(concrete)?.size;
                self.code.u64_const(size);
            }
            Rvalue::AlignOf(ty) => {
                let concrete = self.concrete(*ty)?;
                let align = self.cx.info(concrete)?.align;
                self.code.u64_const(align);
            }
            Rvalue::SizeFrom(source) => self.layout_from(*source, 0)?,
            Rvalue::AlignFrom(source) => self.layout_from(*source, 8)?,
            Rvalue::ConstValue(index) => {
                let term = self.lookup(*index)?;
                let layout::View::Const(number) = self.cx.types.view(term) else {
                    return Err(String::from("a const argument is no number"));
                };
                self.code.u64_const(number);
            }
            Rvalue::IsSame(left, right) => {
                self.push_table(*left)?;
                self.push_table(*right)?;
                self.code.op(emit::I64_EQ);
            }
            Rvalue::FunctionPointer(target) => self.push_function_pointer(target)?,
            Rvalue::CFunctionPointer(_) => return Err(String::from("C function pointers aren't supported")),
            Rvalue::TablePointer(index) => {
                let term = self.lookup(*index)?;
                let address = self.cx.table_of(term)?;
                self.code.u64_const(address);
            }
            Rvalue::StaticPointer(id) => {
                let address = self.cx.static_address(*id)?;
                self.code.u64_const(address);
            }
            Rvalue::ThreadLocalPointer(id) => {
                let address = self.cx.thread_local_address(*id)?;
                self.code.u64_const(address);
            }
            Rvalue::Construct(..) => return Err(String::from("a scalar is constructed")),
            Rvalue::Intrinsic(..) => return Err(String::from("an intrinsic is misplaced")),
        }
        Ok(())
    }

    /// Pushes a type's size or alignment, which are the two words of its table.
    fn layout_from(&mut self, source: GenericArg, offset: u64) -> R<()> {
        match self.generic(source)? {
            Generic::Known(ty) => {
                let info = self.cx.info(ty)?;
                self.code.u64_const(if offset == 0 { info.size } else { info.align });
            }
            Generic::OnStack => {
                self.code.op(emit::I32_WRAP_I64);
                self.code.memory(emit::I64_LOAD, offset);
            }
        }
        Ok(())
    }

    /// Turns the address on the stack, less an offset, into the variant of the value there.
    pub fn push_variant(&mut self, ty: Concrete, offset: u64) -> R<()> {
        let tag = self.cx.tag_info(ty)?;
        if tag.size == 0 {
            self.code.op(emit::DROP);
            self.code.u32_const(tag.untagged.unwrap_or(0));
            return Ok(());
        }
        let opcode = match tag.size {
            1 => emit::I64_LOAD8_U,
            2 => emit::I64_LOAD16_U,
            4 => emit::I64_LOAD32_U,
            _ => emit::I64_LOAD,
        };
        self.code.memory(opcode, offset + tag.offset);
        let mut is_plain = tag.untagged.is_none();
        for (variant, number) in tag.tags.iter().enumerate() {
            if *number != Some(variant as u64) {
                is_plain = false;
            }
        }
        if is_plain {
            self.code.op(emit::I32_WRAP_I64);
            return Ok(());
        }
        let number = self.take(Val::I64);
        let variant = self.take(Val::I32);
        self.code.local_set(number);
        self.code.u32_const(tag.untagged.unwrap_or(0));
        self.code.local_set(variant);
        for (index, own) in tag.tags.iter().enumerate() {
            if let Some(own) = own {
                self.code.u32_const(index as u32);
                self.code.local_get(variant);
                self.code.local_get(number);
                self.code.u64_const(*own);
                self.code.op(emit::I64_EQ);
                self.code.op(emit::SELECT);
                self.code.local_set(variant);
            }
        }
        self.code.local_get(variant);
        self.give_back(Val::I64, number);
        self.give_back(Val::I32, variant);
        Ok(())
    }

    // ---- Operators

    fn unary(&mut self, op: UnaryOp, scalar: Scalar, source: Operand) -> R<()> {
        let val = scalar.val();
        if scalar.is_float() {
            return self.float_unary(op, val, source);
        }
        let bits = scalar.bits();
        match op {
            UnaryOp::Not if scalar == Scalar::Bool => {
                self.push(source)?;
                self.code.op(emit::I32_EQZ);
            }
            UnaryOp::Not => {
                self.push(source)?;
                self.int_const(val, -1);
                self.int_op(val, emit::I32_XOR);
                self.normalize(scalar);
            }
            UnaryOp::Neg => {
                self.int_const(val, 0);
                self.push(source)?;
                self.int_op(val, emit::I32_SUB);
                self.normalize(scalar);
            }
            UnaryOp::Abs(mode) => {
                // The value, its negation, and whether the value is the one to keep.
                self.push(source)?;
                self.int_const(val, 0);
                self.push(source)?;
                self.int_op(val, emit::I32_SUB);
                self.push(source)?;
                self.int_const(val, 0);
                self.int_test(val, emit::I32_GE_S);
                self.code.op(emit::SELECT);
                self.normalize(scalar);
                if mode == Mode::Saturating
                    && let Scalar::Int(ty) = scalar
                {
                    // Only the least value is still negative, and it becomes the greatest.
                    let (_, greatest) = bounds(ty);
                    let kept = self.take(val);
                    self.code.local_set(kept);
                    self.int_const(val, greatest);
                    self.code.local_get(kept);
                    self.code.local_get(kept);
                    self.int_const(val, 0);
                    self.int_test(val, emit::I32_LT_S);
                    self.code.op(emit::SELECT);
                    self.give_back(val, kept);
                }
            }
            UnaryOp::LeadingZeros => {
                self.push_unsigned(source, scalar)?;
                self.int_op(val, emit::I32_CLZ);
                if bits < 32 {
                    self.code.i32_const(32 - bits as i32);
                    self.code.op(emit::I32_SUB);
                }
            }
            UnaryOp::TrailingZeros => {
                self.push(source)?;
                if bits < 32 {
                    self.code.i32_const(1 << bits);
                    self.code.op(emit::I32_OR);
                }
                self.int_op(val, emit::I32_CTZ);
            }
            UnaryOp::CountOnes => {
                self.push_unsigned(source, scalar)?;
                self.int_op(val, emit::I32_POPCNT);
            }
            UnaryOp::SwapBytes | UnaryOp::ReverseBits => {
                self.push_unsigned(source, scalar)?;
                if val == Val::I32 {
                    self.code.op(emit::I64_EXTEND_I32_U);
                }
                self.code.i64_const(bits as i64);
                let name = if op == UnaryOp::SwapBytes { "swap_bytes" } else { "reverse_bits" };
                self.call_support(name)?;
                if val == Val::I32 {
                    self.code.op(emit::I32_WRAP_I64);
                }
                self.normalize(scalar);
            }
            _ => return Err(String::from("an operator is given an integer that it can't take")),
        }
        Ok(())
    }

    /// Pushes an integer with zeros above its own bits, whatever its sign.
    fn push_unsigned(&mut self, source: Operand, scalar: Scalar) -> R<()> {
        self.push(source)?;
        match scalar {
            Scalar::Int(IntTy::I8) => {
                self.code.i32_const(0xff);
                self.code.op(emit::I32_AND);
            }
            Scalar::Int(IntTy::I16) => {
                self.code.i32_const(0xffff);
                self.code.op(emit::I32_AND);
            }
            _ => {}
        }
        Ok(())
    }

    fn float_unary(&mut self, op: UnaryOp, val: Val, source: Operand) -> R<()> {
        match op {
            UnaryOp::Neg => {
                self.push(source)?;
                self.float_op(val, emit::F32_NEG);
            }
            UnaryOp::Abs(_) => {
                self.push(source)?;
                self.float_op(val, emit::F32_ABS);
            }
            UnaryOp::Sqrt(_) => {
                self.push(source)?;
                self.float_op(val, emit::F32_SQRT);
            }
            UnaryOp::IsNan => {
                self.push(source)?;
                self.push(source)?;
                self.float_test(val, emit::F32_NE);
            }
            UnaryOp::Canonical => {
                if val == Val::F64 {
                    self.code.f64_const(0x7ff8_0000_0000_0000);
                } else {
                    self.code.f32_const(0x7fc0_0000);
                }
                self.push(source)?;
                self.push(source)?;
                self.push(source)?;
                self.float_test(val, emit::F32_NE);
                self.code.op(emit::SELECT);
            }
            UnaryOp::ToWhole(_, way) => match way {
                Rounding::TowardZero => {
                    self.push(source)?;
                    self.float_op(val, emit::F32_TRUNC);
                }
                Rounding::TowardNegative => {
                    self.push(source)?;
                    self.float_op(val, emit::F32_FLOOR);
                }
                Rounding::TowardPositive => {
                    self.push(source)?;
                    self.float_op(val, emit::F32_CEIL);
                }
                Rounding::TiesEven => {
                    self.push(source)?;
                    self.float_op(val, emit::F32_NEAREST);
                }
                Rounding::TiesAway => {
                    // The truncation, plus a one of the same sign if at least a half was cut off.
                    let whole = self.new_local(val);
                    self.push(source)?;
                    self.float_op(val, emit::F32_TRUNC);
                    self.code.local_tee(whole);
                    self.float_one(val);
                    self.push(source)?;
                    self.float_op(val, emit::F32_COPYSIGN);
                    self.float_op(val, emit::F32_ADD);
                    self.code.local_get(whole);
                    self.push(source)?;
                    self.code.local_get(whole);
                    self.float_op(val, emit::F32_SUB);
                    self.float_op(val, emit::F32_ABS);
                    self.float_half(val);
                    self.float_test(val, emit::F32_GE);
                    self.code.op(emit::SELECT);
                }
            },
            _ => return Err(String::from("an operator is given a float that it can't take")),
        }
        Ok(())
    }

    fn float_one(&mut self, val: Val) {
        if val == Val::F64 {
            self.code.f64_const(0x3ff0_0000_0000_0000);
        } else {
            self.code.f32_const(0x3f80_0000);
        }
    }

    fn float_half(&mut self, val: Val) {
        if val == Val::F64 {
            self.code.f64_const(0x3fe0_0000_0000_0000);
        } else {
            self.code.f32_const(0x3f00_0000);
        }
    }

    /// Pushes a shift's amount, as the type of what it shifts.
    fn push_amount(&mut self, amount: Operand, val: Val, bits: u32) -> R<()> {
        self.push_as_i64(amount)?;
        if val == Val::I32 {
            self.code.op(emit::I32_WRAP_I64);
        }
        if bits < 32 {
            self.code.i32_const(bits as i32 - 1);
            self.code.op(emit::I32_AND);
        }
        Ok(())
    }

    pub fn binary(&mut self, op: BinaryOp, scalar: Scalar, left: Operand, right: Operand) -> R<()> {
        if scalar.is_float() {
            return self.float_binary(op, scalar.val(), left, right);
        }
        match op {
            BinaryOp::Shl(_) | BinaryOp::Shr(_) | BinaryOp::RotateLeft | BinaryOp::RotateRight => {
                self.shift(op, scalar, left, right)
            }
            _ => {
                self.push(left)?;
                self.push(right)?;
                self.int_binary(op, scalar)
            }
        }
    }

    fn shift(&mut self, op: BinaryOp, scalar: Scalar, left: Operand, right: Operand) -> R<()> {
        let (val, bits) = (scalar.val(), scalar.bits());
        match op {
            BinaryOp::Shl(_) => {
                self.push(left)?;
                self.push_amount(right, val, bits)?;
                self.int_op(val, emit::I32_SHL);
                self.normalize(scalar);
            }
            BinaryOp::Shr(_) => {
                self.push(left)?;
                self.push_amount(right, val, bits)?;
                let opcode = if scalar.is_signed() { emit::I32_SHR_S } else { emit::I32_SHR_U };
                self.int_op(val, opcode);
            }
            _ if bits >= 32 => {
                self.push(left)?;
                self.push_amount(right, val, bits)?;
                let opcode = if op == BinaryOp::RotateLeft { emit::I32_ROTL } else { emit::I32_ROTR };
                self.int_op(val, opcode);
            }
            _ => {
                // Both halves of a narrow rotation, from the value with zeros above it.
                let amount = self.take(Val::I32);
                self.push_amount(right, val, bits)?;
                if op == BinaryOp::RotateRight {
                    // Rotating right by `n` is rotating left by the width less `n`.
                    let kept = self.take(Val::I32);
                    self.code.local_set(kept);
                    self.code.i32_const(bits as i32);
                    self.code.local_get(kept);
                    self.code.op(emit::I32_SUB);
                    self.code.i32_const(bits as i32 - 1);
                    self.code.op(emit::I32_AND);
                    self.give_back(Val::I32, kept);
                }
                self.code.local_set(amount);
                self.push_unsigned(left, scalar)?;
                self.code.local_get(amount);
                self.code.op(emit::I32_SHL);
                self.push_unsigned(left, scalar)?;
                self.code.i32_const(bits as i32);
                self.code.local_get(amount);
                self.code.op(emit::I32_SUB);
                self.code.op(emit::I32_SHR_U);
                self.code.op(emit::I32_OR);
                self.give_back(Val::I32, amount);
                self.code.i32_const(((1u32 << bits) - 1) as i32);
                self.code.op(emit::I32_AND);
                self.normalize(scalar);
            }
        }
        Ok(())
    }

    /// Applies an operator to the two integers, `bool`s or pointers on the stack.
    pub fn int_binary(&mut self, op: BinaryOp, scalar: Scalar) -> R<()> {
        let val = scalar.val();
        let signed = scalar.is_signed();
        match op {
            BinaryOp::Add(mode) | BinaryOp::Sub(mode) | BinaryOp::Mul(mode) if mode == Mode::Saturating => {
                return self.saturating(op, scalar);
            }
            BinaryOp::Add(_) => {
                self.int_op(val, emit::I32_ADD);
                self.normalize(scalar);
            }
            BinaryOp::Sub(_) => {
                self.int_op(val, emit::I32_SUB);
                self.normalize(scalar);
            }
            BinaryOp::Mul(_) => {
                self.int_op(val, emit::I32_MUL);
                self.normalize(scalar);
            }
            BinaryOp::Div(_) if signed && scalar.bits() >= 32 => {
                // The least value over -1 wraps to itself, where WebAssembly would trap.
                let (a, b) = (self.take(val), self.take(val));
                self.code.local_set(b);
                self.code.local_set(a);
                self.code.local_get(b);
                self.int_const(val, -1);
                self.int_test(val, emit::I32_EQ);
                self.code.if_with(val);
                self.int_const(val, 0);
                self.code.local_get(a);
                self.int_op(val, emit::I32_SUB);
                self.code.else_();
                self.code.local_get(a);
                self.code.local_get(b);
                self.int_op(val, emit::I32_DIV_S);
                self.code.end();
                self.give_back(val, a);
                self.give_back(val, b);
            }
            BinaryOp::Div(_) => {
                self.int_op(val, if signed { emit::I32_DIV_S } else { emit::I32_DIV_U });
                self.normalize(scalar);
            }
            BinaryOp::Rem(_) => {
                self.int_op(val, if signed { emit::I32_REM_S } else { emit::I32_REM_U });
                self.normalize(scalar);
            }
            BinaryOp::Min(_) | BinaryOp::Max(_) => {
                // The first is kept unless the second is strictly better.
                let (a, b) = (self.take(val), self.take(val));
                self.code.local_set(b);
                self.code.local_set(a);
                self.code.local_get(b);
                self.code.local_get(a);
                self.code.local_get(b);
                self.code.local_get(a);
                let less = if signed { emit::I32_LT_S } else { emit::I32_LT_U };
                let more = if signed { emit::I32_GT_S } else { emit::I32_GT_U };
                self.int_test(val, if matches!(op, BinaryOp::Min(_)) { less } else { more });
                self.code.op(emit::SELECT);
                self.give_back(val, a);
                self.give_back(val, b);
            }
            BinaryOp::BitAnd => self.int_op(val, emit::I32_AND),
            BinaryOp::BitOr => self.int_op(val, emit::I32_OR),
            BinaryOp::BitXor => self.int_op(val, emit::I32_XOR),
            BinaryOp::BitNand if scalar == Scalar::Bool => {
                self.code.op(emit::I32_AND);
                self.code.op(emit::I32_EQZ);
            }
            BinaryOp::BitNand => {
                self.int_op(val, emit::I32_AND);
                self.int_const(val, -1);
                self.int_op(val, emit::I32_XOR);
                self.normalize(scalar);
            }
            BinaryOp::Eq => self.int_test(val, emit::I32_EQ),
            BinaryOp::Ne => self.int_test(val, emit::I32_NE),
            BinaryOp::Lt => self.int_test(val, if signed { emit::I32_LT_S } else { emit::I32_LT_U }),
            BinaryOp::Le => self.int_test(val, if signed { emit::I32_LE_S } else { emit::I32_LE_U }),
            BinaryOp::Gt => self.int_test(val, if signed { emit::I32_GT_S } else { emit::I32_GT_U }),
            BinaryOp::Ge => self.int_test(val, if signed { emit::I32_GE_S } else { emit::I32_GE_U }),
            BinaryOp::ThreeWay => {
                let (a, b) = (self.take(val), self.take(val));
                self.code.local_set(b);
                self.code.local_set(a);
                self.code.local_get(a);
                self.code.local_get(b);
                self.int_test(val, if signed { emit::I32_GT_S } else { emit::I32_GT_U });
                self.code.local_get(a);
                self.code.local_get(b);
                self.int_test(val, if signed { emit::I32_LT_S } else { emit::I32_LT_U });
                self.code.op(emit::I32_SUB);
                self.give_back(val, a);
                self.give_back(val, b);
            }
            BinaryOp::BitDeposit | BinaryOp::BitExtract | BinaryOp::CarrylessMul => {
                let name = match op {
                    BinaryOp::BitDeposit => "bit_deposit",
                    BinaryOp::BitExtract => "bit_extract",
                    _ => "carryless_mul",
                };
                if val == Val::I32 {
                    let b = self.take(Val::I32);
                    self.code.local_set(b);
                    self.unsigned_on_stack(scalar);
                    self.code.op(emit::I64_EXTEND_I32_U);
                    self.code.local_get(b);
                    self.unsigned_on_stack(scalar);
                    self.code.op(emit::I64_EXTEND_I32_U);
                    self.give_back(Val::I32, b);
                }
                self.call_support(name)?;
                if val == Val::I32 {
                    self.code.op(emit::I32_WRAP_I64);
                }
                self.normalize(scalar);
            }
            _ => return Err(String::from("an operator is given integers that it can't take")),
        }
        Ok(())
    }

    fn unsigned_on_stack(&mut self, scalar: Scalar) {
        match scalar {
            Scalar::Int(IntTy::I8) => {
                self.code.i32_const(0xff);
                self.code.op(emit::I32_AND);
            }
            Scalar::Int(IntTy::I16) => {
                self.code.i32_const(0xffff);
                self.code.op(emit::I32_AND);
            }
            _ => {}
        }
    }

    /// Saturating arithmetic on the two integers on the stack.
    fn saturating(&mut self, op: BinaryOp, scalar: Scalar) -> R<()> {
        let Scalar::Int(ty) = scalar else {
            return Err(String::from("only an integer saturates"));
        };
        let code = match op {
            BinaryOp::Add(_) => 0,
            BinaryOp::Sub(_) => 1,
            _ => 2,
        };
        if scalar.val() == Val::I32 {
            // In 64 bits the result is exact, and is then clamped.
            let b = self.take(Val::I32);
            self.code.local_set(b);
            self.widen(scalar)?;
            self.code.local_get(b);
            self.widen(scalar)?;
            self.give_back(Val::I32, b);
            self.code.op(match code {
                0 => emit::I64_ADD,
                1 => emit::I64_SUB,
                _ => emit::I64_MUL,
            });
            self.clamp(true, ty);
            self.code.op(emit::I32_WRAP_I64);
            return Ok(());
        }
        self.code.i64_const(code);
        self.code.i64_const(ty.is_signed() as i64);
        self.call_support("saturating64")
    }

    /// Clamps the `i64` on the stack, which is signed or not, to an integer type's range.
    fn clamp(&mut self, from_signed: bool, to: IntTy) {
        let (least, greatest) = bounds(to);
        let value = self.take(Val::I64);
        self.code.local_set(value);
        if from_signed {
            if to == IntTy::U64 {
                // Only a negative number is out of range.
                self.code.i64_const(0);
                self.code.local_get(value);
                self.code.local_get(value);
                self.code.i64_const(0);
                self.code.op(emit::I64_LT_S);
                self.code.op(emit::SELECT);
            } else {
                self.code.i64_const(least);
                self.code.local_get(value);
                self.code.local_get(value);
                self.code.i64_const(least);
                self.code.op(emit::I64_LT_S);
                self.code.op(emit::SELECT);
                self.code.local_set(value);
                self.code.i64_const(greatest);
                self.code.local_get(value);
                self.code.local_get(value);
                self.code.i64_const(greatest);
                self.code.op(emit::I64_GT_S);
                self.code.op(emit::SELECT);
            }
        } else if to == IntTy::U64 {
            self.code.local_get(value);
        } else {
            self.code.i64_const(greatest);
            self.code.local_get(value);
            self.code.local_get(value);
            self.code.i64_const(greatest);
            self.code.op(emit::I64_GT_U);
            self.code.op(emit::SELECT);
        }
        self.give_back(Val::I64, value);
    }

    fn float_binary(&mut self, op: BinaryOp, val: Val, left: Operand, right: Operand) -> R<()> {
        match op {
            BinaryOp::Min(_) | BinaryOp::Max(_) => {
                // The second, if the first is a NaN or the second is strictly better.
                self.push(right)?;
                self.push(left)?;
                self.push(left)?;
                self.push(left)?;
                self.float_test(val, emit::F32_NE);
                self.push(left)?;
                self.push(right)?;
                self.float_test(val, if matches!(op, BinaryOp::Min(_)) { emit::F32_GT } else { emit::F32_LT });
                self.code.op(emit::I32_OR);
                self.code.op(emit::SELECT);
                return Ok(());
            }
            BinaryOp::Rem(_) => {
                for side in [left, right] {
                    self.push(side)?;
                    if val == Val::F32 {
                        self.code.op(emit::F64_PROMOTE_F32);
                    }
                    self.code.op(emit::I64_REINTERPRET_F64);
                }
                self.call_support("float_remainder")?;
                self.code.op(emit::F64_REINTERPRET_I64);
                if val == Val::F32 {
                    self.code.op(emit::F32_DEMOTE_F64);
                }
                return Ok(());
            }
            _ => {}
        }
        self.push(left)?;
        self.push(right)?;
        match op {
            BinaryOp::Add(_) => self.float_op(val, emit::F32_ADD),
            BinaryOp::Sub(_) => self.float_op(val, emit::F32_SUB),
            BinaryOp::Mul(_) => self.float_op(val, emit::F32_MUL),
            BinaryOp::Div(_) => self.float_op(val, emit::F32_DIV),
            BinaryOp::Minimum(_) => self.float_op(val, emit::F32_MIN),
            BinaryOp::Maximum(_) => self.float_op(val, emit::F32_MAX),
            BinaryOp::CopySign => self.float_op(val, emit::F32_COPYSIGN),
            BinaryOp::Eq => self.float_test(val, emit::F32_EQ),
            BinaryOp::Ne => self.float_test(val, emit::F32_NE),
            BinaryOp::Lt => self.float_test(val, emit::F32_LT),
            BinaryOp::Le => self.float_test(val, emit::F32_LE),
            BinaryOp::Gt => self.float_test(val, emit::F32_GT),
            BinaryOp::Ge => self.float_test(val, emit::F32_GE),
            _ => return Err(String::from("an operator is given floats that it can't take")),
        }
        Ok(())
    }

    // ---- Casts

    fn cast(&mut self, kind: Cast, from: Ty, to: Scalar, source: Operand) -> R<()> {
        let Some(from) = self.scalar(from)? else {
            return self.narrow_wide(kind, source, to);
        };
        self.push(source)?;
        self.convert(kind, from, to)
    }

    /// Converts the scalar on the stack.
    pub fn convert(&mut self, kind: Cast, from: Scalar, to: Scalar) -> R<()> {
        match (from.is_float(), to.is_float()) {
            (false, false) => {
                if kind == Cast::Saturating
                    && let Scalar::Int(target) = to
                {
                    self.widen(from)?;
                    self.clamp(from.is_signed(), target);
                    if to.val() == Val::I32 {
                        self.code.op(emit::I32_WRAP_I64);
                    }
                    return Ok(());
                }
                match (from.val(), to.val()) {
                    (Val::I32, Val::I64) => self.widen(from)?,
                    (Val::I64, Val::I32) => self.code.op(emit::I32_WRAP_I64),
                    _ => {}
                }
                self.normalize(to);
                if to == Scalar::Bool && from != Scalar::Bool {
                    self.code.i32_const(1);
                    self.code.op(emit::I32_AND);
                }
            }
            (false, true) => {
                if kind == Cast::Bits {
                    self.code.op(if to == Scalar::F32 {
                        emit::F32_REINTERPRET_I32
                    } else {
                        emit::F64_REINTERPRET_I64
                    });
                    return Ok(());
                }
                let signed = from.is_signed();
                let opcode = match (from.val(), to) {
                    (Val::I32, Scalar::F32) if signed => emit::F32_CONVERT_I32_S,
                    (Val::I32, Scalar::F32) => emit::F32_CONVERT_I32_U,
                    (Val::I32, _) if signed => emit::F64_CONVERT_I32_S,
                    (Val::I32, _) => emit::F64_CONVERT_I32_U,
                    (_, Scalar::F32) if signed => emit::F32_CONVERT_I64_S,
                    (_, Scalar::F32) => emit::F32_CONVERT_I64_U,
                    (_, _) if signed => emit::F64_CONVERT_I64_S,
                    (_, _) => emit::F64_CONVERT_I64_U,
                };
                self.code.op(opcode);
            }
            (true, false) => {
                if kind == Cast::Bits {
                    self.code.op(if from == Scalar::F32 {
                        emit::I32_REINTERPRET_F32
                    } else {
                        emit::I64_REINTERPRET_F64
                    });
                    return Ok(());
                }
                // A saturating truncation gives 0 for a NaN, and is then clamped if the type is narrow.
                let signed = to.is_signed();
                let wide = to.val() == Val::I64;
                let opcode = match (from, wide, signed) {
                    (Scalar::F32, false, true) => emit::SAT_I32_F32_S,
                    (Scalar::F32, false, false) => emit::SAT_I32_F32_U,
                    (Scalar::F32, true, true) => emit::SAT_I64_F32_S,
                    (Scalar::F32, true, false) => emit::SAT_I64_F32_U,
                    (_, false, true) => emit::SAT_I32_F64_S,
                    (_, false, false) => emit::SAT_I32_F64_U,
                    (_, true, true) => emit::SAT_I64_F64_S,
                    (_, true, false) => emit::SAT_I64_F64_U,
                };
                self.code.prefixed(opcode);
                if let Scalar::Int(target) = to
                    && target.width() < 32
                {
                    self.code.op(if signed { emit::I64_EXTEND_I32_S } else { emit::I64_EXTEND_I32_U });
                    self.clamp(signed, target);
                    self.code.op(emit::I32_WRAP_I64);
                }
            }
            (true, true) => match (from, to) {
                (Scalar::F32, Scalar::F64) => self.code.op(emit::F64_PROMOTE_F32),
                (Scalar::F64, Scalar::F32) => self.code.op(emit::F32_DEMOTE_F64),
                _ => {}
            },
        }
        Ok(())
    }

    // ---- Values in memory

    fn operands_of(rvalue: &Rvalue<'_>) -> Vec<Operand> {
        let mut found = Vec::new();
        match rvalue {
            Rvalue::Operand(a)
            | Rvalue::Unary(_, _, a)
            | Rvalue::Cast(_, _, a)
            | Rvalue::TruncatingCast(_, _, a)
            | Rvalue::SaturatingCast(_, _, a)
            | Rvalue::BitCast(_, _, a)
            | Rvalue::RoundingCast(_, _, _, a)
            | Rvalue::Extract(a, _, _) => found.push(*a),
            Rvalue::Binary(_, _, a, b) => {
                found.push(*a);
                found.push(*b);
            }
            Rvalue::Construct(_, _, sources) | Rvalue::Intrinsic(_, sources) => {
                for source in sources.clone() {
                    found.push(source);
                }
            }
            _ => {}
        }
        found
    }

    pub fn names_local(operands: &[Operand], target: Local) -> bool {
        for operand in operands {
            if let Operand::Copy(local) = operand
                && *local == target
            {
                return true;
            }
        }
        false
    }

    /// Writes a value to the home of a local that is in memory.
    pub fn in_memory(&mut self, target: Local, slot: Slot, rvalue: &Rvalue<'_>) -> R<()> {
        if let Rvalue::Operand(Operand::Copy(source)) = rvalue
            && *source == target
        {
            return Ok(());
        }
        let aliased = !matches!(rvalue, Rvalue::Operand(_))
            && Self::names_local(&Self::operands_of(rvalue), target);
        let to = self.take(Val::I32);
        let temporary = self.begin_result(target, aliased)?;
        self.code.local_set(to);
        self.fill(to, slot.ty, slot.info.size, rvalue)?;
        self.give_back(Val::I32, to);
        self.finish_result(target, temporary)
    }

    /// Writes a value at the address in a local.
    fn fill(&mut self, to: u32, ty: Concrete, size: u64, rvalue: &Rvalue<'_>) -> R<()> {
        match rvalue {
            Rvalue::Operand(source) => {
                self.code.local_get(to);
                self.push(*source)?;
                self.copy_bytes(size);
            }
            Rvalue::Construct(_, variant, sources) => self.construct(to, ty, *variant, sources)?,
            Rvalue::Extract(source, variant, index) => {
                let (from, _) = self.operand_info(*source)?;
                let (offset, _) = self.cx.field(from, *variant, *index as u64)?;
                self.code.local_get(to);
                self.push(*source)?;
                if offset != 0 {
                    self.code.u32_const(offset as u32);
                    self.code.op(emit::I32_ADD);
                }
                self.copy_bytes(size);
            }
            Rvalue::Load(place) => self.load_to(to, place, size)?,
            Rvalue::Unary(op, ty, source) => self.wide_unary(to, *op, *ty, *source)?,
            Rvalue::Binary(op, ty, left, right) => self.wide_binary(to, *op, *ty, *left, *right)?,
            Rvalue::Cast(from, to_ty, source) => self.widen_to(to, Cast::Exact, *from, *to_ty, *source)?,
            Rvalue::TruncatingCast(from, to_ty, source) => {
                self.widen_to(to, Cast::Truncating, *from, *to_ty, *source)?
            }
            Rvalue::SaturatingCast(from, to_ty, source) => {
                self.widen_to(to, Cast::Saturating, *from, *to_ty, *source)?
            }
            _ => return Err(String::from("a value in memory is computed in a way that isn't supported")),
        }
        Ok(())
    }

    fn load_to(&mut self, to: u32, place: &Place<'_>, size: u64) -> R<()> {
        self.code.local_get(to);
        self.push_place_address(place)?;
        self.copy_bytes(size);
        Ok(())
    }

    /// Stores the fields of a variant, and then its tag, which may lie over a field's bytes.
    pub fn construct(&mut self, to: u32, ty: Concrete, variant: u32, sources: &List<'_, Operand>) -> R<()> {
        let mut index = 0u64;
        for source in sources.clone() {
            let (offset, field) = self.cx.field(ty, variant, index)?;
            let info = self.cx.info(field)?;
            match info.kind {
                Kind::Zero => {}
                Kind::Word(scalar) => {
                    self.code.local_get(to);
                    self.push(source)?;
                    self.store_scalar(scalar, offset);
                }
                Kind::Memory => {
                    self.code.local_get(to);
                    if offset != 0 {
                        self.code.u32_const(offset as u32);
                        self.code.op(emit::I32_ADD);
                    }
                    self.push(source)?;
                    self.copy_bytes(info.size);
                }
            }
            index += 1;
        }
        let tag = self.cx.tag_info(ty)?;
        if let Some(Some(number)) = tag.tags.get(variant as usize) {
            self.code.local_get(to);
            self.code.u64_const(*number);
            let opcode = match tag.size {
                1 => emit::I64_STORE8,
                2 => emit::I64_STORE16,
                4 => emit::I64_STORE32,
                _ => emit::I64_STORE,
            };
            self.code.memory(opcode, tag.offset);
        }
        Ok(())
    }
}
