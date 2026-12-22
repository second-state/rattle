// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! SIMD. WebAssembly's own vectors are of 128 bits only, so a vector here is its lanes in memory, one
//! after another as in an array, and an operation is code for each lane in turn.

use crate::emit::{self, Val};
use crate::function::Fx;
use crate::state::{Kind, R, Scalar};
use layout::{Concrete, View};
use mir::{Intrinsic, Local, Mask, Operand, Rvalue, VectorOp};

impl<'c, 'u> Fx<'c, 'u> {
    /// The type of a vector's lanes, and how many it has.
    fn lanes_of(&mut self, ty: Concrete) -> R<(Scalar, u64)> {
        let View::Simd(lane, count) = self.cx.types.view(ty) else {
            return Err(String::from("a vector operation is on no vector"));
        };
        match self.cx.info(lane)?.kind {
            Kind::Word(scalar) => Ok((scalar, count)),
            _ => Err(String::from("a vector's lanes are no scalars")),
        }
    }

    /// Pushes one lane of a vector, or a scalar as it is.
    fn push_lane(&mut self, source: Operand, index: u64) -> R<Scalar> {
        let outer = self.lane.replace(index);
        let pushed = self.push(source);
        self.lane = outer;
        match pushed?.1.kind {
            Kind::Word(scalar) => Ok(scalar),
            _ => Err(String::from("a lane is no scalar")),
        }
    }

    /// Pushes one lane as an `i64` without a sign.
    fn push_lane_index(&mut self, source: Operand, index: u64) -> R<()> {
        let scalar = self.push_lane(source, index)?;
        if scalar.val() == Val::I32 {
            if scalar.bits() < 32 {
                self.code.i32_const(((1u32 << scalar.bits()) - 1) as i32);
                self.code.op(emit::I32_AND);
            }
            self.code.op(emit::I64_EXTEND_I32_U);
        }
        Ok(())
    }

    /// Pushes whether a mask has a lane.
    fn push_active(&mut self, mask: Mask, index: u64) -> R<()> {
        match mask {
            Mask::TrueLanes(source) => {
                self.push_lane(source, index)?;
            }
            Mask::TopBits(source) => {
                let scalar = self.push_lane(source, index)?;
                match scalar.val() {
                    Val::I32 => {
                        self.code.i32_const(scalar.bits() as i32 - 1);
                        self.code.op(emit::I32_SHR_U);
                        self.code.i32_const(1);
                        self.code.op(emit::I32_AND);
                    }
                    Val::I64 => {
                        self.code.i64_const(63);
                        self.code.op(emit::I64_SHR_U);
                        self.code.op(emit::I32_WRAP_I64);
                    }
                    _ => return Err(String::from("a mask is of floats")),
                }
            }
            Mask::SetBits(source) => {
                self.push_as_i64(source)?;
                self.code.u64_const(index);
                self.code.op(emit::I64_SHR_U);
                self.code.op(emit::I32_WRAP_I64);
                self.code.i32_const(1);
                self.code.op(emit::I32_AND);
            }
            Mask::FirstLanes(source) => {
                self.push_as_i64(source)?;
                self.code.u64_const(index);
                self.code.op(emit::I64_GT_U);
            }
        }
        Ok(())
    }

    /// Pushes the value of an rvalue in one lane.
    fn push_in_lane(&mut self, index: u64, ty: Concrete, scalar: Scalar, rvalue: &Rvalue<'_>) -> R<()> {
        let outer = self.lane.replace(index);
        let done = match rvalue {
            Rvalue::Intrinsic(name, sources) => {
                let mut operands = Vec::new();
                for source in sources.clone() {
                    operands.push(source);
                }
                match name {
                    Intrinsic::Offset if operands.len() == 2 => self.push_offset(operands[0], operands[1]),
                    Intrinsic::Addr | Intrinsic::ExposeProvenance | Intrinsic::WithExposedProvenance
                        if operands.len() == 1 =>
                    {
                        self.push_as_i64(operands[0])
                    }
                    Intrinsic::WithAddr if operands.len() == 2 => self.push_as_i64(operands[1]),
                    Intrinsic::FunnelShl | Intrinsic::FunnelShr if operands.len() == 3 => {
                        self.push_funnel(name, &operands)
                    }
                    _ => Err(String::from("an intrinsic doesn't work on lanes")),
                }
            }
            _ => self.word(0, ty, scalar, rvalue),
        };
        self.lane = outer;
        done
    }

    fn push_offset(&mut self, pointer: Operand, bytes: Operand) -> R<()> {
        self.push_as_i64(pointer)?;
        self.push_as_i64(bytes)?;
        self.code.op(emit::I64_ADD);
        Ok(())
    }

    /// Pushes the address of a whole vector, even where an operand stands for one of its lanes.
    fn push_whole(&mut self, vector: Operand) -> R<()> {
        let outer = self.lane.take();
        let pushed = self.push(vector);
        self.lane = outer;
        match pushed?.1.kind {
            Kind::Memory => Ok(()),
            _ => Err(String::from("a vector isn't in memory")),
        }
    }

    /// Pushes the address of a vector's lane whose index is in a local, counted in lanes.
    fn push_lane_address(&mut self, vector: Operand, index: u32, size: u64) -> R<()> {
        self.push_whole(vector)?;
        self.code.local_get(index);
        self.code.op(emit::I32_WRAP_I64);
        self.code.u32_const(size as u32);
        self.code.op(emit::I32_MUL);
        self.code.op(emit::I32_ADD);
        Ok(())
    }

    pub fn vector(&mut self, target: Local, op: &VectorOp<'_>) -> R<()> {
        let slot = self.slot(target)?;
        match op {
            VectorOp::Fold(op, start, source) => {
                let ty = self.operand_type(*source)?;
                let (scalar, count) = self.lanes_of(ty)?;
                self.push(*start)?;
                self.pop_to(target)?;
                for index in 0..count {
                    let outer = self.lane.replace(index);
                    let done = self.binary(*op, scalar, Operand::Copy(target), *source);
                    self.lane = outer;
                    done?;
                    self.pop_to(target)?;
                }
                Ok(())
            }
            VectorOp::GetLane(source, position) => {
                let ty = self.operand_type(*source)?;
                let (scalar, _) = self.lanes_of(ty)?;
                let index = self.take(Val::I64);
                self.push_as_i64(*position)?;
                self.code.local_set(index);
                self.push_lane_address(*source, index, scalar.size())?;
                self.load_scalar(scalar, 0);
                self.give_back(Val::I64, index);
                self.pop_to(target)
            }
            VectorOp::ToBitmask(mask) => {
                let ty = self.operand_type(*mask)?;
                let (scalar, count) = self.lanes_of(ty)?;
                if count > 64 {
                    return Err(String::from("a mask has more than 64 lanes"));
                }
                self.code.i64_const(0);
                for index in 0..count {
                    let by_lane = if scalar == Scalar::Bool { Mask::TrueLanes(*mask) } else { Mask::TopBits(*mask) };
                    self.push_active(by_lane, index)?;
                    self.code.op(emit::I64_EXTEND_I32_U);
                    self.code.u64_const(index);
                    self.code.op(emit::I64_SHL);
                    self.code.op(emit::I64_OR);
                }
                self.pop_to(target)
            }
            VectorOp::FromArray(source) | VectorOp::ToArray(source) | VectorOp::Reinterpret(source) => {
                // An array has its elements as a vector has its lanes, and so do two vectors of one size.
                let (_, from) = self.operand_info(*source)?;
                if from.kind != Kind::Memory || slot.info.kind != Kind::Memory {
                    return Err(String::from("a vector isn't in memory"));
                }
                self.push_home(target)?;
                self.push(*source)?;
                self.copy_bytes(from.size.min(slot.info.size));
                Ok(())
            }
            VectorOp::MaskedStore(mask, pointer, source) => self.store_lanes(*mask, *pointer, false, *source),
            VectorOp::Scatter(mask, pointers, source) => self.store_lanes(*mask, *pointers, true, *source),
            VectorOp::Sha256Rounds(state, words) => {
                self.push_home(target)?;
                self.code.op(emit::I64_EXTEND_I32_U);
                self.push_whole(*state)?;
                self.code.op(emit::I64_EXTEND_I32_U);
                self.push_whole(*words)?;
                self.code.op(emit::I64_EXTEND_I32_U);
                self.call_support("sha256_rounds")
            }
            VectorOp::Sha256Schedule(words) => {
                self.push_home(target)?;
                self.code.op(emit::I64_EXTEND_I32_U);
                self.push_whole(*words)?;
                self.code.op(emit::I64_EXTEND_I32_U);
                self.call_support("sha256_schedule")
            }
            _ => self.build(target, op),
        }
    }

    fn store_lanes(&mut self, mask: Mask, pointers: Operand, is_scattered: bool, source: Operand) -> R<()> {
        let ty = self.operand_type(source)?;
        let (scalar, count) = self.lanes_of(ty)?;
        for index in 0..count {
            self.push_active(mask, index)?;
            self.code.if_();
            if is_scattered {
                self.push_lane(pointers, index)?;
                self.code.op(emit::I32_WRAP_I64);
                self.push_lane(source, index)?;
                self.store_scalar(scalar, 0);
            } else {
                self.push_address(pointers)?;
                self.push_lane(source, index)?;
                self.store_scalar(scalar, index * scalar.size());
            }
            self.code.end();
        }
        Ok(())
    }

    /// Makes a vector lane by lane. It is made apart from its home, which an operand may be.
    fn build(&mut self, target: Local, op: &VectorOp<'_>) -> R<()> {
        let slot = self.slot(target)?;
        let View::Simd(lane_type, _) = self.cx.types.view(slot.ty) else {
            return Err(String::from("a vector operation makes no vector"));
        };
        let (scalar, count) = self.lanes_of(slot.ty)?;
        let size = scalar.size();
        let made = self.frame_space(slot.info.size, slot.info.align);
        for index in 0..count {
            self.push_frame_address(made);
            self.build_lane(index, count, lane_type, scalar, op)?;
            self.store_scalar(scalar, index * size);
        }
        self.push_home(target)?;
        self.push_frame_address(made);
        self.copy_bytes(slot.info.size);
        Ok(())
    }

    fn build_lane(&mut self, index: u64, count: u64, ty: Concrete, scalar: Scalar, op: &VectorOp<'_>) -> R<()> {
        let val = scalar.val();
        match op {
            VectorOp::EachLane(rvalue) => self.push_in_lane(index, ty, scalar, rvalue),
            VectorOp::AllOnesIf(test) => {
                // Nothing less a `bool` is all zeros or all ones.
                match val {
                    Val::I32 => self.code.i32_const(0),
                    Val::I64 => self.code.i64_const(0),
                    _ => return Err(String::from("a mask is of floats")),
                }
                self.push_in_lane(index, ty, Scalar::Bool, test)?;
                if val == Val::I64 {
                    self.code.op(emit::I64_EXTEND_I32_U);
                    self.code.op(emit::I64_SUB);
                } else {
                    self.code.op(emit::I32_SUB);
                }
                Ok(())
            }
            VectorOp::LaneIndices => {
                self.push_constant(scalar, index as u128);
                Ok(())
            }
            VectorOp::Select(mask, on_true, on_false) => {
                self.push_lane(*on_true, index)?;
                self.push_lane(*on_false, index)?;
                self.push_active(*mask, index)?;
                self.code.op(emit::SELECT);
                Ok(())
            }
            VectorOp::SetLane(source, position, new) => {
                self.push(*new)?;
                self.push_lane(*source, index)?;
                self.push_as_i64(*position)?;
                self.code.u64_const(index);
                self.code.op(emit::I64_EQ);
                self.code.op(emit::SELECT);
                Ok(())
            }
            VectorOp::Shuffle(first, second, indices) => {
                let Some(from) = indices.clone().nth(index as usize) else {
                    return Err(String::from("a shuffle lacks an index"));
                };
                let first_type = self.operand_type(*first)?;
                let (_, first_count) = self.lanes_of(first_type)?;
                if (from as u64) < first_count {
                    self.push_lane(*first, from as u64)?;
                } else {
                    self.push_lane(*second, from as u64 - first_count)?;
                }
                Ok(())
            }
            VectorOp::ShuffleBy(first, second, indices) => {
                let first_type = self.operand_type(*first)?;
                let (_, first_count) = self.lanes_of(first_type)?;
                let from = self.take(Val::I64);
                self.push_lane_index(*indices, index)?;
                self.code.local_set(from);
                // The address of the lane in the first vector, or in the second.
                self.push_lane_address(*first, from, scalar.size())?;
                self.push_lane_address(*second, from, scalar.size())?;
                self.code.u32_const((first_count * scalar.size()) as u32);
                self.code.op(emit::I32_SUB);
                self.code.local_get(from);
                self.code.u64_const(first_count);
                self.code.op(emit::I64_LT_U);
                self.code.op(emit::SELECT);
                self.load_scalar(scalar, 0);
                self.give_back(Val::I64, from);
                Ok(())
            }
            VectorOp::Swizzle(block, table, indices) => {
                let table_type = self.operand_type(*table)?;
                let (_, table_count) = self.lanes_of(table_type)?;
                let (start, size) = match block {
                    Some(size) => {
                        if *size == 0 || table_count != count || count % *size as u64 != 0 {
                            return Err(String::from("a swizzle's blocks don't fit"));
                        }
                        (index - index % *size as u64, *size as u64)
                    }
                    None => (0, table_count),
                };
                let from = self.take(Val::I64);
                self.push_lane_index(*indices, index)?;
                self.code.local_set(from);
                // An index past the table gives zero, so only one inside it is loaded from.
                self.local_below(from, size);
                self.code.if_with(val);
                self.push_whole(*table)?;
                self.code.local_get(from);
                self.code.op(emit::I32_WRAP_I64);
                self.code.u32_const(start as u32);
                self.code.op(emit::I32_ADD);
                self.code.u32_const(scalar.size() as u32);
                self.code.op(emit::I32_MUL);
                self.code.op(emit::I32_ADD);
                self.load_scalar(scalar, 0);
                self.code.else_();
                self.push_constant(scalar, 0);
                self.code.end();
                self.give_back(Val::I64, from);
                Ok(())
            }
            VectorOp::ToBools(mask) => self.push_active(*mask, index),
            VectorOp::MaskedLoad(mask, pointer, fallback) => {
                self.push_active(*mask, index)?;
                self.code.if_with(val);
                self.push_address(*pointer)?;
                self.load_scalar(scalar, index * scalar.size());
                self.code.else_();
                self.push_lane(*fallback, index)?;
                self.code.end();
                Ok(())
            }
            VectorOp::Gather(mask, pointers, fallback) => {
                self.push_active(*mask, index)?;
                self.code.if_with(val);
                self.push_lane(*pointers, index)?;
                self.code.op(emit::I32_WRAP_I64);
                self.load_scalar(scalar, 0);
                self.code.else_();
                self.push_lane(*fallback, index)?;
                self.code.end();
                Ok(())
            }
            _ => Err(String::from("a vector operation makes no lanes")),
        }
    }

    fn local_below(&mut self, local: u32, bound: u64) {
        self.code.local_get(local);
        self.code.u64_const(bound);
        self.code.op(emit::I64_LT_U);
    }
}
