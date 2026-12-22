// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! WebAssembly's binary format: numbers, instructions and sections.

/// A value type, by its byte in the binary format.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Val {
    I32,
    I64,
    F32,
    F64,
}

impl Val {
    pub fn byte(self) -> u8 {
        match self {
            Val::I32 => 0x7f,
            Val::I64 => 0x7e,
            Val::F32 => 0x7d,
            Val::F64 => 0x7c,
        }
    }
}

/// A function type.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Signature {
    pub params: Vec<Val>,
    pub result: Option<Val>,
}

pub fn write_u32(out: &mut Vec<u8>, value: u32) {
    write_u64(out, value as u64);
}

pub fn write_u64(out: &mut Vec<u8>, value: u64) {
    let mut rest = value;
    loop {
        let byte = (rest & 0x7f) as u8;
        rest >>= 7;
        if rest == 0 {
            out.push(byte);
            return;
        }
        out.push(byte | 0x80);
    }
}

pub fn write_i64(out: &mut Vec<u8>, value: i64) {
    let mut rest = value;
    loop {
        let byte = (rest & 0x7f) as u8;
        rest >>= 7;
        let done = (rest == 0 && byte & 0x40 == 0) || (rest == -1 && byte & 0x40 != 0);
        if done {
            out.push(byte);
            return;
        }
        out.push(byte | 0x80);
    }
}

pub fn write_name(out: &mut Vec<u8>, name: &str) {
    write_u32(out, name.len() as u32);
    out.extend_from_slice(name.as_bytes());
}

/// Appends a section, with its size.
pub fn write_section(out: &mut Vec<u8>, id: u8, body: &[u8]) {
    out.push(id);
    write_u32(out, body.len() as u32);
    out.extend_from_slice(body);
}

// Control.
pub const UNREACHABLE: u8 = 0x00;
pub const BLOCK: u8 = 0x02;
pub const LOOP: u8 = 0x03;
pub const IF: u8 = 0x04;
pub const ELSE: u8 = 0x05;
pub const END: u8 = 0x0b;
pub const BR: u8 = 0x0c;
pub const BR_IF: u8 = 0x0d;
pub const RETURN: u8 = 0x0f;
pub const CALL: u8 = 0x10;
pub const CALL_INDIRECT: u8 = 0x11;
pub const DROP: u8 = 0x1a;
pub const SELECT: u8 = 0x1b;
pub const EMPTY: u8 = 0x40;

// Memory. Each is followed by an alignment and an offset.
pub const I32_LOAD: u8 = 0x28;
pub const I64_LOAD: u8 = 0x29;
pub const F32_LOAD: u8 = 0x2a;
pub const F64_LOAD: u8 = 0x2b;
pub const I32_LOAD8_S: u8 = 0x2c;
pub const I32_LOAD8_U: u8 = 0x2d;
pub const I32_LOAD16_S: u8 = 0x2e;
pub const I32_LOAD16_U: u8 = 0x2f;
pub const I64_LOAD8_U: u8 = 0x31;
pub const I64_LOAD16_U: u8 = 0x33;
pub const I64_LOAD32_U: u8 = 0x35;
pub const I32_STORE: u8 = 0x36;
pub const I64_STORE: u8 = 0x37;
pub const F32_STORE: u8 = 0x38;
pub const F64_STORE: u8 = 0x39;
pub const I32_STORE8: u8 = 0x3a;
pub const I32_STORE16: u8 = 0x3b;
pub const I64_STORE8: u8 = 0x3c;
pub const I64_STORE16: u8 = 0x3d;
pub const I64_STORE32: u8 = 0x3e;
pub const MEMORY_SIZE: u8 = 0x3f;
pub const MEMORY_GROW: u8 = 0x40;

// Comparisons of `i32`. Those of `i64` are 0x0b further on.
pub const I32_EQZ: u8 = 0x45;
pub const I32_EQ: u8 = 0x46;
pub const I32_NE: u8 = 0x47;
pub const I32_LT_S: u8 = 0x48;
pub const I32_LT_U: u8 = 0x49;
pub const I32_GT_S: u8 = 0x4a;
pub const I32_GT_U: u8 = 0x4b;
pub const I32_LE_S: u8 = 0x4c;
pub const I32_LE_U: u8 = 0x4d;
pub const I32_GE_S: u8 = 0x4e;
pub const I32_GE_U: u8 = 0x4f;
pub const I64_EQZ: u8 = 0x50;
pub const I64_EQ: u8 = 0x51;
pub const I64_NE: u8 = 0x52;
pub const I64_LT_S: u8 = 0x53;
pub const I64_LT_U: u8 = 0x54;
pub const I64_GT_S: u8 = 0x55;
pub const I64_GT_U: u8 = 0x56;
pub const I64_LE_S: u8 = 0x57;
pub const I64_LE_U: u8 = 0x58;
pub const I64_GE_S: u8 = 0x59;
pub const I64_GE_U: u8 = 0x5a;

// Comparisons of `f32`. Those of `f64` are 6 further on.
pub const F32_EQ: u8 = 0x5b;
pub const F32_NE: u8 = 0x5c;
pub const F32_LT: u8 = 0x5d;
pub const F32_GT: u8 = 0x5e;
pub const F32_LE: u8 = 0x5f;
pub const F32_GE: u8 = 0x60;
pub const F64_EQ: u8 = 0x61;
pub const F64_NE: u8 = 0x62;
pub const F64_LT: u8 = 0x63;
pub const F64_GT: u8 = 0x64;
pub const F64_LE: u8 = 0x65;
pub const F64_GE: u8 = 0x66;

// Arithmetic on `i32`. That on `i64` is 0x12 further on.
pub const I32_CLZ: u8 = 0x67;
pub const I32_CTZ: u8 = 0x68;
pub const I32_POPCNT: u8 = 0x69;
pub const I32_ADD: u8 = 0x6a;
pub const I32_SUB: u8 = 0x6b;
pub const I32_MUL: u8 = 0x6c;
pub const I32_DIV_S: u8 = 0x6d;
pub const I32_DIV_U: u8 = 0x6e;
pub const I32_REM_S: u8 = 0x6f;
pub const I32_REM_U: u8 = 0x70;
pub const I32_AND: u8 = 0x71;
pub const I32_OR: u8 = 0x72;
pub const I32_XOR: u8 = 0x73;
pub const I32_SHL: u8 = 0x74;
pub const I32_SHR_S: u8 = 0x75;
pub const I32_SHR_U: u8 = 0x76;
pub const I32_ROTL: u8 = 0x77;
pub const I32_ROTR: u8 = 0x78;
pub const I64_CLZ: u8 = 0x79;
pub const I64_CTZ: u8 = 0x7a;
pub const I64_POPCNT: u8 = 0x7b;
pub const I64_ADD: u8 = 0x7c;
pub const I64_SUB: u8 = 0x7d;
pub const I64_MUL: u8 = 0x7e;
pub const I64_DIV_S: u8 = 0x7f;
pub const I64_DIV_U: u8 = 0x80;
pub const I64_REM_S: u8 = 0x81;
pub const I64_REM_U: u8 = 0x82;
pub const I64_AND: u8 = 0x83;
pub const I64_OR: u8 = 0x84;
pub const I64_XOR: u8 = 0x85;
pub const I64_SHL: u8 = 0x86;
pub const I64_SHR_S: u8 = 0x87;
pub const I64_SHR_U: u8 = 0x88;
pub const I64_ROTL: u8 = 0x89;
pub const I64_ROTR: u8 = 0x8a;

// Arithmetic on `f32`. That on `f64` is 0x0e further on.
pub const F32_ABS: u8 = 0x8b;
pub const F32_NEG: u8 = 0x8c;
pub const F32_CEIL: u8 = 0x8d;
pub const F32_FLOOR: u8 = 0x8e;
pub const F32_TRUNC: u8 = 0x8f;
pub const F32_NEAREST: u8 = 0x90;
pub const F32_SQRT: u8 = 0x91;
pub const F32_ADD: u8 = 0x92;
pub const F32_SUB: u8 = 0x93;
pub const F32_MUL: u8 = 0x94;
pub const F32_DIV: u8 = 0x95;
pub const F32_MIN: u8 = 0x96;
pub const F32_MAX: u8 = 0x97;
pub const F32_COPYSIGN: u8 = 0x98;
pub const F64_ABS: u8 = 0x99;
pub const F64_NEG: u8 = 0x9a;
pub const F64_CEIL: u8 = 0x9b;
pub const F64_FLOOR: u8 = 0x9c;
pub const F64_TRUNC: u8 = 0x9d;
pub const F64_NEAREST: u8 = 0x9e;
pub const F64_SQRT: u8 = 0x9f;
pub const F64_ADD: u8 = 0xa0;
pub const F64_SUB: u8 = 0xa1;
pub const F64_MUL: u8 = 0xa2;
pub const F64_DIV: u8 = 0xa3;
pub const F64_MIN: u8 = 0xa4;
pub const F64_MAX: u8 = 0xa5;
pub const F64_COPYSIGN: u8 = 0xa6;

// Conversions.
pub const I32_WRAP_I64: u8 = 0xa7;
pub const I32_TRUNC_F32_S: u8 = 0xa8;
pub const I32_TRUNC_F32_U: u8 = 0xa9;
pub const I32_TRUNC_F64_S: u8 = 0xaa;
pub const I32_TRUNC_F64_U: u8 = 0xab;
pub const I64_EXTEND_I32_S: u8 = 0xac;
pub const I64_EXTEND_I32_U: u8 = 0xad;
pub const I64_TRUNC_F32_S: u8 = 0xae;
pub const I64_TRUNC_F32_U: u8 = 0xaf;
pub const I64_TRUNC_F64_S: u8 = 0xb0;
pub const I64_TRUNC_F64_U: u8 = 0xb1;
pub const F32_CONVERT_I32_S: u8 = 0xb2;
pub const F32_CONVERT_I32_U: u8 = 0xb3;
pub const F32_CONVERT_I64_S: u8 = 0xb4;
pub const F32_CONVERT_I64_U: u8 = 0xb5;
pub const F32_DEMOTE_F64: u8 = 0xb6;
pub const F64_CONVERT_I32_S: u8 = 0xb7;
pub const F64_CONVERT_I32_U: u8 = 0xb8;
pub const F64_CONVERT_I64_S: u8 = 0xb9;
pub const F64_CONVERT_I64_U: u8 = 0xba;
pub const F64_PROMOTE_F32: u8 = 0xbb;
pub const I32_REINTERPRET_F32: u8 = 0xbc;
pub const I64_REINTERPRET_F64: u8 = 0xbd;
pub const F32_REINTERPRET_I32: u8 = 0xbe;
pub const F64_REINTERPRET_I64: u8 = 0xbf;
pub const I32_EXTEND8_S: u8 = 0xc0;
pub const I32_EXTEND16_S: u8 = 0xc1;

// After the prefix 0xfc: saturating truncations, and operations on runs of bytes.
pub const SAT_I32_F32_S: u32 = 0;
pub const SAT_I32_F32_U: u32 = 1;
pub const SAT_I32_F64_S: u32 = 2;
pub const SAT_I32_F64_U: u32 = 3;
pub const SAT_I64_F32_S: u32 = 4;
pub const SAT_I64_F32_U: u32 = 5;
pub const SAT_I64_F64_S: u32 = 6;
pub const SAT_I64_F64_U: u32 = 7;
pub const MEMORY_COPY: u32 = 10;
pub const MEMORY_FILL: u32 = 11;

/// The instructions of one function, or a part of one.
pub struct Code {
    pub bytes: Vec<u8>,
}

impl Code {
    pub fn new() -> Self {
        Code { bytes: Vec::new() }
    }

    pub fn op(&mut self, opcode: u8) {
        self.bytes.push(opcode);
    }

    pub fn append(&mut self, other: &Code) {
        self.bytes.extend_from_slice(&other.bytes);
    }

    pub fn i32_const(&mut self, value: i32) {
        self.bytes.push(0x41);
        write_i64(&mut self.bytes, value as i64);
    }

    /// A constant whose bits are these, whatever its sign.
    pub fn u32_const(&mut self, value: u32) {
        self.i32_const(value as i32);
    }

    pub fn i64_const(&mut self, value: i64) {
        self.bytes.push(0x42);
        write_i64(&mut self.bytes, value);
    }

    pub fn u64_const(&mut self, value: u64) {
        self.i64_const(value as i64);
    }

    pub fn f32_const(&mut self, bits: u32) {
        self.bytes.push(0x43);
        self.bytes.extend_from_slice(&bits.to_le_bytes());
    }

    pub fn f64_const(&mut self, bits: u64) {
        self.bytes.push(0x44);
        self.bytes.extend_from_slice(&bits.to_le_bytes());
    }

    pub fn local_get(&mut self, local: u32) {
        self.bytes.push(0x20);
        write_u32(&mut self.bytes, local);
    }

    pub fn local_set(&mut self, local: u32) {
        self.bytes.push(0x21);
        write_u32(&mut self.bytes, local);
    }

    pub fn local_tee(&mut self, local: u32) {
        self.bytes.push(0x22);
        write_u32(&mut self.bytes, local);
    }

    pub fn global_get(&mut self, global: u32) {
        self.bytes.push(0x23);
        write_u32(&mut self.bytes, global);
    }

    pub fn global_set(&mut self, global: u32) {
        self.bytes.push(0x24);
        write_u32(&mut self.bytes, global);
    }

    pub fn call(&mut self, function: u32) {
        self.bytes.push(CALL);
        write_u32(&mut self.bytes, function);
    }

    pub fn call_indirect(&mut self, signature: u32) {
        self.bytes.push(CALL_INDIRECT);
        write_u32(&mut self.bytes, signature);
        self.bytes.push(0);
    }

    /// A load or a store. The alignment is only a hint, so it is always given as one byte.
    pub fn memory(&mut self, opcode: u8, offset: u64) {
        self.bytes.push(opcode);
        self.bytes.push(0);
        write_u64(&mut self.bytes, offset);
    }

    pub fn block(&mut self) {
        self.bytes.push(BLOCK);
        self.bytes.push(EMPTY);
    }

    pub fn loop_(&mut self) {
        self.bytes.push(LOOP);
        self.bytes.push(EMPTY);
    }

    pub fn if_(&mut self) {
        self.bytes.push(IF);
        self.bytes.push(EMPTY);
    }

    pub fn if_with(&mut self, result: Val) {
        self.bytes.push(IF);
        self.bytes.push(result.byte());
    }

    pub fn else_(&mut self) {
        self.bytes.push(ELSE);
    }

    pub fn end(&mut self) {
        self.bytes.push(END);
    }

    pub fn br(&mut self, depth: u32) {
        self.bytes.push(BR);
        write_u32(&mut self.bytes, depth);
    }

    pub fn br_if(&mut self, depth: u32) {
        self.bytes.push(BR_IF);
        write_u32(&mut self.bytes, depth);
    }

    pub fn prefixed(&mut self, opcode: u32) {
        self.bytes.push(0xfc);
        write_u32(&mut self.bytes, opcode);
    }

    pub fn memory_copy(&mut self) {
        self.prefixed(MEMORY_COPY);
        self.bytes.push(0);
        self.bytes.push(0);
    }

    pub fn memory_fill(&mut self) {
        self.prefixed(MEMORY_FILL);
        self.bytes.push(0);
    }

    pub fn memory_size(&mut self) {
        self.bytes.push(MEMORY_SIZE);
        self.bytes.push(0);
    }

    pub fn memory_grow(&mut self) {
        self.bytes.push(MEMORY_GROW);
        self.bytes.push(0);
    }
}

/// A function's body: its locals after the parameters, and its instructions.
pub fn function_body(locals: &[Val], code: &Code) -> Vec<u8> {
    let mut body = Vec::new();
    let mut runs: Vec<(u32, Val)> = Vec::new();
    for local in locals {
        let count = runs.len();
        if count > 0 && runs[count - 1].1 == *local {
            runs[count - 1].0 += 1;
        } else {
            runs.push((1, *local));
        }
    }
    write_u32(&mut body, runs.len() as u32);
    for run in &runs {
        write_u32(&mut body, run.0);
        body.push(run.1.byte());
    }
    body.extend_from_slice(&code.bytes);
    body.push(END);
    let mut sized = Vec::new();
    write_u32(&mut sized, body.len() as u32);
    sized.extend_from_slice(&body);
    sized
}
