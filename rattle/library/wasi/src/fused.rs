// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! A product and a sum that round once, which WebAssembly has no instruction for. The floats come
//! and go as their bits.

use crate::bits::product;
use crate::raw::{add, sub};

const TOP: u64 = 1 << 52;

/// A 128-bit number, shifted left by less than 128.
fn shifted_left(high: u64, low: u64, by: u64) -> (u64, u64) {
    if by == 0 {
        (high, low)
    } else if by < 64 {
        ((high << by) | (low >> sub(64, by)), low << by)
    } else if by == 64 {
        (low, 0)
    } else {
        (low << sub(by, 64), 0)
    }
}

/// A 128-bit number shifted right, and whether a set bit was lost.
fn shifted_right(high: u64, low: u64, by: u64) -> (u64, u64, bool) {
    if by == 0 {
        (high, low, false)
    } else if by < 64 {
        let rest = sub(64, by);
        (high >> by, (low >> by) | (high << rest), (low << rest) != 0)
    } else if by == 64 {
        (0, high, low != 0)
    } else if by < 128 {
        (0, high >> sub(by, 64), low != 0 || (high << sub(128, by)) != 0)
    } else {
        (0, 0, (high | low) != 0)
    }
}

/// Twice a number, with a last bit for what a shift lost.
fn guarded(high: u64, low: u64, lost: bool) -> (u64, u64) {
    let (high, low) = shifted_left(high, low, 1);
    (high, low | lost as u64)
}

/// The fraction with its leading one at bit 52, and the power of two that it is times. The float
/// is finite and isn't zero.
fn parts(bits: u64) -> (u64, i64) {
    let exponent = ((bits >> 52) & 0x7ff) as i64;
    let fraction = bits & (TOP - 1);
    if exponent == 0 {
        let shift = fraction.leading_zeros() as u64 - 11;
        (fraction << shift, -1074 - shift as i64)
    } else {
        (fraction | TOP, exponent - 1075)
    }
}

/// `a * b + c` on 64-bit floats, rounded once.
pub fn fused64(a: u64, b: u64, c: u64) -> u64 {
    let (x, y, z) = (f64::from_bits(a), f64::from_bits(b), f64::from_bits(c));
    let is_special = |bits: u64| (bits >> 52) & 0x7ff == 0x7ff;
    if is_special(a) || is_special(b) || (a << 1) == 0 || (b << 1) == 0 {
        // The product is exact.
        return (x * y + z).to_bits();
    }
    if is_special(c) {
        // The product is finite, even where the rounded one wouldn't be.
        return (z + z).to_bits();
    }
    if (c << 1) == 0 {
        return (x * y).to_bits();
    }
    let ((ma, xa), (mb, xb), (mc, xc)) = (parts(a), parts(b), parts(c));
    let (product_sign, addend_sign) = ((a ^ b) >> 63, c >> 63);
    let (low, high) = product(ma, mb);
    let product_power = xa + xb;
    let ahead = xc - product_power;
    // Both are brought to one power of two. The one that is shifted right loses bits, which can't
    // reach the other's leading bits, so one more bit below both records that it did.
    let (power, first, second) = if ahead >= 0 && ahead <= 64 {
        let (addend_high, addend_low) = shifted_left(0, mc, ahead as u64);
        (product_power, guarded(high, low, false), guarded(addend_high, addend_low, false))
    } else if ahead > 64 {
        let by = if ahead - 64 > 128 { 128 } else { (ahead - 64) as u64 };
        let (high, low, lost) = shifted_right(high, low, by);
        (xc - 64, guarded(high, low, lost), guarded(mc, 0, false))
    } else {
        let by = if -ahead > 128 { 128 } else { (-ahead) as u64 };
        let (addend_high, addend_low, lost) = shifted_right(0, mc, by);
        (product_power, guarded(high, low, false), guarded(addend_high, addend_low, lost))
    };
    let power = power - 1;
    let (sign, sum_high, sum_low) = if product_sign == addend_sign {
        let sum_low = add(first.1, second.1);
        let carry = (sum_low < first.1) as u64;
        (product_sign, add(add(first.0, second.0), carry), sum_low)
    } else {
        let is_less = first.0 < second.0 || (first.0 == second.0 && first.1 < second.1);
        let (more, less, sign) = if is_less { (second, first, addend_sign) } else { (first, second, product_sign) };
        let borrow = (more.1 < less.1) as u64;
        (sign, sub(sub(more.0, less.0), borrow), sub(more.1, less.1))
    };
    if (sum_high | sum_low) == 0 {
        return 0;
    }
    let leading = if sum_high != 0 {
        127 - sum_high.leading_zeros() as i64
    } else {
        63 - sum_low.leading_zeros() as i64
    };
    let exponent = leading + power + 1023;
    if exponent >= 2047 {
        return (sign << 63) | (0x7ff << 52);
    }
    // A float below the least normal one has its last bit at 2^-1074.
    let shift = if exponent >= 1 { leading - 52 } else { -power - 1074 };
    let (fraction, rounds_up) = if shift <= 0 {
        (shifted_left(sum_high, sum_low, (-shift) as u64).1, false)
    } else {
        let by = if shift - 1 > 128 { 128 } else { (shift - 1) as u64 };
        let (_, kept, lost) = shifted_right(sum_high, sum_low, by);
        let fraction = kept >> 1;
        (fraction, kept & 1 != 0 && (lost || fraction & 1 != 0))
    };
    let bits = if exponent >= 1 { add((exponent as u64) << 52, sub(fraction, TOP)) } else { fraction };
    (sign << 63) | add(bits, rounds_up as u64)
}

/// `a * b + c` on 32-bit floats, rounded once. The product is exact in 64 bits. Its sum with `c`
/// is rounded to an odd last bit if it isn't exact, which the last rounding then can't be misled by.
pub fn fused32(a: u64, b: u64, c: u64) -> u64 {
    let x = f32::from_bits(a as u32) as f64;
    let y = f32::from_bits(b as u32) as f64;
    let z = f32::from_bits(c as u32) as f64;
    let exact = x * y;
    let sum = exact + z;
    let bits = sum.to_bits();
    if (bits >> 52) & 0x7ff == 0x7ff || (bits << 1) == 0 {
        return (sum as f32).to_bits() as u64;
    }
    let part = sum - exact;
    let error = (exact - (sum - part)) + (z - part);
    let mut odd = bits;
    if error != 0.0 && bits & 1 == 0 {
        odd = if (error < 0.0) == (sum < 0.0) { add(bits, 1) } else { sub(bits, 1) };
    }
    (f64::from_bits(odd) as f32).to_bits() as u64
}
