// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Operations on up to 64 bits that WebAssembly has no instruction for.

use crate::memory::get8;
use crate::raw::{add, mul, sub};

/// -1, 0 or 1, as the first bytes are less than, the same as or more than the second.
pub fn compare_bytes(left: u64, right: u64, size: u64) -> i64 {
    let mut index = 0;
    while index < size {
        let (a, b) = (get8(left + index), get8(right + index));
        if a != b {
            return if a < b { -1 } else { 1 };
        }
        index += 1;
    }
    0
}

fn swapped(value: u64) -> u64 {
    let mut x = value;
    x = ((x >> 8) & 0x00ff_00ff_00ff_00ff) | ((x & 0x00ff_00ff_00ff_00ff) << 8);
    x = ((x >> 16) & 0x0000_ffff_0000_ffff) | ((x & 0x0000_ffff_0000_ffff) << 16);
    (x >> 32) | (x << 32)
}

/// Reverses the bytes of an integer of this many bits, which are 8, 16, 32 or 64.
pub fn swap_bytes(value: u64, bits: u64) -> u64 {
    swapped(value) >> (64 - bits)
}

pub fn reverse_bits(value: u64, bits: u64) -> u64 {
    let mut x = value;
    x = ((x >> 1) & 0x5555_5555_5555_5555) | ((x & 0x5555_5555_5555_5555) << 1);
    x = ((x >> 2) & 0x3333_3333_3333_3333) | ((x & 0x3333_3333_3333_3333) << 2);
    x = ((x >> 4) & 0x0f0f_0f0f_0f0f_0f0f) | ((x & 0x0f0f_0f0f_0f0f_0f0f) << 4);
    swapped(x) >> (64 - bits)
}

/// Puts the low bits of a value at the places of a mask's ones.
pub fn bit_deposit(value: u64, mask: u64) -> u64 {
    let (mut result, mut from, mut place) = (0, 0, 0);
    while place < 64 {
        if (mask >> place) & 1 != 0 {
            result |= ((value >> from) & 1) << place;
            from += 1;
        }
        place += 1;
    }
    result
}

/// Gathers the bits of a value at the places of a mask's ones.
pub fn bit_extract(value: u64, mask: u64) -> u64 {
    let (mut result, mut to, mut place) = (0, 0, 0);
    while place < 64 {
        if (mask >> place) & 1 != 0 {
            result |= ((value >> place) & 1) << to;
            to += 1;
        }
        place += 1;
    }
    result
}

/// The low and the high word of a product without carries.
pub fn carryless(left: u64, right: u64) -> (u64, u64) {
    let (mut low, mut high, mut place) = (0u64, 0u64, 0u64);
    while place < 64 {
        if (right >> place) & 1 != 0 {
            low ^= left << place;
            if place > 0 {
                high ^= left >> sub(64, place);
            }
        }
        place = add(place, 1);
    }
    (low, high)
}

pub fn carryless_mul(left: u64, right: u64) -> u64 {
    carryless(left, right).0
}

/// The low and the high word of an unsigned product.
pub fn product(left: u64, right: u64) -> (u64, u64) {
    let mask = 0xffff_ffff;
    let (a0, a1) = (left & mask, left >> 32);
    let (b0, b1) = (right & mask, right >> 32);
    let low = mul(a0, b0);
    let middle = add(mul(a1, b0), low >> 32);
    let other = add(mul(a0, b1), middle & mask);
    let high = add(add(mul(a1, b1), middle >> 32), other >> 32);
    ((other << 32) | (low & mask), high)
}

/// The high word of a signed product, from that of the unsigned one.
pub fn signed_high(left: u64, right: u64, high: u64) -> u64 {
    let mut high = high;
    if left >> 63 != 0 {
        high = sub(high, right);
    }
    if right >> 63 != 0 {
        high = sub(high, left);
    }
    high
}

fn is_negative(value: u64) -> bool {
    value >> 63 != 0
}

const LEAST: u64 = 1 << 63;
const GREATEST: u64 = LEAST - 1;

/// A sum (0), a difference (1) or a product (2) of 64 bits, which stops at the type's bounds.
pub fn saturating64(left: u64, right: u64, operation: u64, is_signed: u64) -> u64 {
    match (operation, is_signed != 0) {
        (0, false) => {
            let sum = add(left, right);
            if sum < left { u64::MAX } else { sum }
        }
        (1, false) => {
            if right > left { 0 } else { left - right }
        }
        (_, false) => {
            let (low, high) = product(left, right);
            if high != 0 { u64::MAX } else { low }
        }
        (0, true) => {
            let sum = add(left, right);
            if is_negative(left) == is_negative(right) && is_negative(sum) != is_negative(left) {
                if is_negative(left) { LEAST } else { GREATEST }
            } else {
                sum
            }
        }
        (1, true) => {
            let difference = sub(left, right);
            if is_negative(left) != is_negative(right) && is_negative(difference) != is_negative(left) {
                if is_negative(left) { LEAST } else { GREATEST }
            } else {
                difference
            }
        }
        (_, true) => {
            let (low, high) = product(left, right);
            let high = signed_high(left, right, high);
            let fits = if is_negative(low) { high == u64::MAX } else { high == 0 };
            if fits {
                low
            } else if is_negative(left) != is_negative(right) {
                LEAST
            } else {
                GREATEST
            }
        }
    }
}

/// The low bits of two words that are shifted as one, to the left or to the right.
pub fn funnel(to_the_left: u64, bits: u64, high: u64, low: u64, amount: u64) -> u64 {
    let amount = amount % bits;
    if amount == 0 {
        return if to_the_left != 0 { high } else { low };
    }
    if to_the_left != 0 {
        let moved = if bits == 64 { high << amount } else { (high << amount) & ((1 << bits) - 1) };
        moved | (low >> (bits - amount))
    } else {
        let moved = if bits == 64 { high << (64 - amount) } else { (high << (bits - amount)) & ((1 << bits) - 1) };
        moved | (low >> amount)
    }
}

/// The remainder of a division of two floats, with the sign of the first. It takes and gives bits.
pub fn float_remainder(left: u64, right: u64) -> u64 {
    let sign = left & LEAST;
    let (mut a, b) = (left & GREATEST, right & GREATEST);
    let infinity = 0x7ff << 52;
    if a > infinity || b > infinity {
        return left | right | (1 << 51);
    }
    if a == infinity || b == 0 {
        return infinity | (1 << 51);
    }
    if b == infinity || a < b {
        return left;
    }
    if a == b {
        return sign;
    }
    let (mut ea, mut ma) = parts(a);
    let (eb, mb) = parts(b);
    while ea > eb {
        if ma >= mb {
            ma -= mb;
        }
        ma <<= 1;
        ea -= 1;
    }
    if ma >= mb {
        ma -= mb;
    }
    if ma == 0 {
        return sign;
    }
    // Back to a float, whose exponent counts from 1 where a subnormal one would be 0.
    while ma < (1 << 52) && ea > 1 {
        ma <<= 1;
        ea -= 1;
    }
    if ea < 1 {
        ma >>= (1 - ea) as u64;
    }
    a = if ma >= (1 << 52) { ((ea as u64) << 52) | (ma & ((1 << 52) - 1)) } else { ma };
    sign | a
}

/// A positive float's exponent and its integer, where a subnormal one has the exponent 1 and is
/// shifted so that both kinds compare alike.
fn parts(bits: u64) -> (i64, u64) {
    let exponent = (bits >> 52) as i64;
    let fraction = bits & ((1 << 52) - 1);
    if exponent != 0 {
        return (exponent, fraction | (1 << 52));
    }
    let shift = fraction.leading_zeros() as i64 - 11;
    (1 - shift, fraction << (shift as u64))
}
