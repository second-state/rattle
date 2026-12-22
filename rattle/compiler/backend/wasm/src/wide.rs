// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Integers of 128 bits, which live in memory as two words. The support crate does their arithmetic.

use crate::emit::{self, Val};
use crate::function::Fx;
use crate::state::{Kind, R, Scalar};
use crate::values::Cast;
use mir::{BinaryOp, IntTy, Mode, Operand, Ty, UnaryOp};

// The numbers that `wasi::wide_binary` and `wasi::wide_unary` know the operators by.
pub const ADD: i64 = 0;
pub const SUB: i64 = 1;
pub const MUL: i64 = 2;
pub const DIV: i64 = 3;
pub const REM: i64 = 4;
pub const AND: i64 = 5;
pub const OR: i64 = 6;
pub const XOR: i64 = 7;
pub const NAND: i64 = 8;
pub const SHL: i64 = 9;
pub const SHR: i64 = 10;
pub const ROTATE_LEFT: i64 = 11;
pub const ROTATE_RIGHT: i64 = 12;
pub const MIN: i64 = 13;
pub const MAX: i64 = 14;
pub const SATURATING_ADD: i64 = 15;
pub const SATURATING_SUB: i64 = 16;
pub const SATURATING_MUL: i64 = 17;

pub const NEG: i64 = 0;
pub const NOT: i64 = 1;
pub const ABS: i64 = 2;
pub const LEADING_ZEROS: i64 = 3;
pub const TRAILING_ZEROS: i64 = 4;
pub const COUNT_ONES: i64 = 5;
pub const SWAP_BYTES: i64 = 6;
pub const REVERSE_BITS: i64 = 7;

impl<'c, 'u> Fx<'c, 'u> {
    /// Whether a type is `i128`. It fails for any type but the two of 128 bits.
    fn wide_sign(&mut self, ty: Ty) -> R<bool> {
        let concrete = self.concrete(ty)?;
        match self.cx.is_wide_int(concrete) {
            Some(signed) => Ok(signed),
            None => Err(String::from("an operator's type is no scalar")),
        }
    }

    /// Pushes the low and then the high word of a 128-bit integer.
    pub fn push_halves(&mut self, operand: Operand) -> R<()> {
        match operand {
            Operand::Constant(_, bits) => {
                self.code.u64_const(bits);
                self.code.i64_const(0);
            }
            Operand::WideConstant(_, bits) => {
                self.code.u64_const(bits as u64);
                self.code.u64_const((bits >> 64) as u64);
            }
            Operand::Copy(local) => {
                self.push_home(local)?;
                self.code.memory(emit::I64_LOAD, 0);
                self.push_home(local)?;
                self.code.memory(emit::I64_LOAD, 8);
            }
        }
        Ok(())
    }

    pub fn wide_unary_to_word(&mut self, op: UnaryOp, ty: Ty, source: Operand, to: Scalar) -> R<()> {
        let _ = (op, ty, source, to);
        Err(String::from("an operator on 128 bits gives a scalar"))
    }

    /// Pushes the `bool` or the `i8` of a comparison of two 128-bit integers.
    pub fn wide_compare(&mut self, op: BinaryOp, ty: Ty, left: Operand, right: Operand) -> R<()> {
        let signed = self.wide_sign(ty)?;
        self.code.i64_const(signed as i64);
        self.push_halves(left)?;
        self.push_halves(right)?;
        self.call_support("wide_compare")?;
        let test = match op {
            BinaryOp::Eq => emit::I64_EQ,
            BinaryOp::Ne => emit::I64_NE,
            BinaryOp::Lt => emit::I64_LT_S,
            BinaryOp::Le => emit::I64_LE_S,
            BinaryOp::Gt => emit::I64_GT_S,
            BinaryOp::Ge => emit::I64_GE_S,
            BinaryOp::ThreeWay => {
                self.code.op(emit::I32_WRAP_I64);
                return Ok(());
            }
            _ => return Err(String::from("an operator on 128 bits gives a scalar")),
        };
        self.code.i64_const(0);
        self.code.op(test);
        Ok(())
    }

    pub fn wide_unary(&mut self, to: u32, op: UnaryOp, ty: Ty, source: Operand) -> R<()> {
        let signed = self.wide_sign(ty)?;
        let code = match op {
            UnaryOp::Neg => NEG,
            UnaryOp::Not => NOT,
            UnaryOp::Abs(_) => ABS,
            UnaryOp::LeadingZeros => LEADING_ZEROS,
            UnaryOp::TrailingZeros => TRAILING_ZEROS,
            UnaryOp::CountOnes => COUNT_ONES,
            UnaryOp::SwapBytes => SWAP_BYTES,
            UnaryOp::ReverseBits => REVERSE_BITS,
            _ => return Err(String::from("an operator is given an integer that it can't take")),
        };
        self.code.i64_const(code);
        self.code.i64_const(signed as i64);
        self.push_halves(source)?;
        self.code.local_get(to);
        self.code.op(emit::I64_EXTEND_I32_U);
        self.call_support("wide_unary")
    }

    pub fn wide_binary(&mut self, to: u32, op: BinaryOp, ty: Ty, left: Operand, right: Operand) -> R<()> {
        let signed = self.wide_sign(ty)?;
        let (code, is_shift) = match op {
            BinaryOp::Add(Mode::Saturating) => (SATURATING_ADD, false),
            BinaryOp::Sub(Mode::Saturating) => (SATURATING_SUB, false),
            BinaryOp::Mul(Mode::Saturating) => (SATURATING_MUL, false),
            BinaryOp::Add(_) => (ADD, false),
            BinaryOp::Sub(_) => (SUB, false),
            BinaryOp::Mul(_) => (MUL, false),
            BinaryOp::Div(_) => (DIV, false),
            BinaryOp::Rem(_) => (REM, false),
            BinaryOp::BitAnd => (AND, false),
            BinaryOp::BitOr => (OR, false),
            BinaryOp::BitXor => (XOR, false),
            BinaryOp::BitNand => (NAND, false),
            BinaryOp::Min(_) => (MIN, false),
            BinaryOp::Max(_) => (MAX, false),
            BinaryOp::Shl(_) => (SHL, true),
            BinaryOp::Shr(_) => (SHR, true),
            BinaryOp::RotateLeft => (ROTATE_LEFT, true),
            BinaryOp::RotateRight => (ROTATE_RIGHT, true),
            _ => return Err(String::from("an operator on 128 bits isn't supported")),
        };
        self.code.i64_const(code);
        self.code.i64_const(signed as i64);
        self.push_halves(left)?;
        if is_shift {
            // The amount may be of any integer type.
            self.push_as_i64(right)?;
            self.code.i64_const(0);
        } else {
            self.push_halves(right)?;
        }
        self.code.local_get(to);
        self.code.op(emit::I64_EXTEND_I32_U);
        self.call_support("wide_binary")
    }

    /// Casts to a 128-bit integer, at the address in a local.
    pub fn widen_to(&mut self, to: u32, kind: Cast, from: Ty, to_ty: Ty, source: Operand) -> R<()> {
        let to_signed = self.wide_sign(to_ty)?;
        let from_ty = self.concrete(from)?;
        let info = self.cx.info(from_ty)?;
        match info.kind {
            Kind::Memory => {
                let from_signed = self.wide_sign(from)?;
                if kind == Cast::Saturating && from_signed != to_signed {
                    self.code.i64_const(from_signed as i64);
                    self.push_halves(source)?;
                    self.code.local_get(to);
                    self.code.op(emit::I64_EXTEND_I32_U);
                    return self.call_support("wide_resign");
                }
                self.code.local_get(to);
                self.push(source)?;
                self.copy_bytes(16);
            }
            Kind::Word(scalar) if scalar.is_float() => {
                self.push(source)?;
                if scalar == Scalar::F32 {
                    self.code.op(emit::F64_PROMOTE_F32);
                }
                self.code.op(emit::I64_REINTERPRET_F64);
                self.code.i64_const(to_signed as i64);
                self.code.local_get(to);
                self.code.op(emit::I64_EXTEND_I32_U);
                self.call_support("wide_from_float")?;
            }
            Kind::Word(scalar) => {
                let low = self.take(Val::I64);
                self.push(source)?;
                self.widen(scalar)?;
                if kind == Cast::Saturating && scalar.is_signed() && !to_signed {
                    // A negative number becomes 0.
                    let kept = self.take(Val::I64);
                    self.code.local_set(kept);
                    self.code.i64_const(0);
                    self.code.local_get(kept);
                    self.code.local_get(kept);
                    self.code.i64_const(0);
                    self.code.op(emit::I64_LT_S);
                    self.code.op(emit::SELECT);
                    self.give_back(Val::I64, kept);
                    self.code.local_set(low);
                    self.code.local_get(to);
                    self.code.local_get(low);
                    self.code.memory(emit::I64_STORE, 0);
                    self.code.local_get(to);
                    self.code.i64_const(0);
                    self.code.memory(emit::I64_STORE, 8);
                } else {
                    self.code.local_set(low);
                    self.code.local_get(to);
                    self.code.local_get(low);
                    self.code.memory(emit::I64_STORE, 0);
                    self.code.local_get(to);
                    if scalar.is_signed() {
                        self.code.local_get(low);
                        self.code.i64_const(63);
                        self.code.op(emit::I64_SHR_S);
                    } else {
                        self.code.i64_const(0);
                    }
                    self.code.memory(emit::I64_STORE, 8);
                }
                self.give_back(Val::I64, low);
            }
            Kind::Zero => return Err(String::from("a cast is from no value")),
        }
        Ok(())
    }

    /// Pushes a scalar that is cast from a 128-bit integer.
    pub fn narrow_wide(&mut self, kind: Cast, source: Operand, to: Scalar) -> R<()> {
        let ty = self.operand_type(source)?;
        let Some(signed) = self.cx.is_wide_int(ty) else {
            return Err(String::from("a cast is from no scalar"));
        };
        if to.is_float() {
            self.push_halves(source)?;
            self.code.i64_const(signed as i64);
            self.call_support("wide_to_float")?;
            self.code.op(emit::F64_REINTERPRET_I64);
            if to == Scalar::F32 {
                self.code.op(emit::F32_DEMOTE_F64);
            }
            return Ok(());
        }
        if kind == Cast::Saturating {
            self.push_halves(source)?;
            self.code.i64_const(signed as i64);
            self.code.i64_const(to.bits() as i64);
            self.code.i64_const(to.is_signed() as i64);
            self.call_support("wide_saturate")?;
        } else {
            self.push_halves(source)?;
            self.code.op(emit::DROP);
        }
        self.convert(Cast::Truncating, Scalar::Int(IntTy::U64), to)
    }
}
