// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Integers of 128 bits, as a low and a high word. The backend's `wide.rs` has the operators' numbers.

use crate::bits::{carryless, product, signed_high};
use crate::memory::put;
use crate::raw::{add, mul, proc_exit, sub};

#[derive(Clone, Copy, PartialEq, Eq)]
struct Wide {
    low: u64,
    high: u64,
}

const ZERO: Wide = Wide { low: 0, high: 0 };
const ALL: Wide = Wide {
    low: u64::MAX,
    high: u64::MAX,
};
const TOP: u64 = 1 << 63;

fn wide(low: u64, high: u64) -> Wide {
    Wide { low, high }
}

fn is_negative(a: Wide) -> bool {
    a.high >> 63 != 0
}

fn least(is_signed: bool) -> Wide {
    if is_signed { wide(0, TOP) } else { ZERO }
}

fn greatest(is_signed: bool) -> Wide {
    if is_signed { wide(u64::MAX, TOP - 1) } else { ALL }
}

fn sum(a: Wide, b: Wide) -> Wide {
    let low = add(a.low, b.low);
    let carry = if low < a.low { 1 } else { 0 };
    wide(low, add(add(a.high, b.high), carry))
}

fn negated(a: Wide) -> Wide {
    sum(wide(!a.low, !a.high), wide(1, 0))
}

fn difference(a: Wide, b: Wide) -> Wide {
    sum(a, negated(b))
}

fn times(a: Wide, b: Wide) -> Wide {
    let (low, high) = product(a.low, b.low);
    wide(low, add(high, add(mul(a.low, b.high), mul(a.high, b.low))))
}

fn below(a: Wide, b: Wide) -> bool {
    a.high < b.high || (a.high == b.high && a.low < b.low)
}

/// -1, 0 or 1.
fn compared(is_signed: bool, a: Wide, b: Wide) -> i64 {
    let (a, b) = if is_signed { (wide(a.low, a.high ^ TOP), wide(b.low, b.high ^ TOP)) } else { (a, b) };
    if below(a, b) {
        -1
    } else if a == b {
        0
    } else {
        1
    }
}

fn left(a: Wide, amount: u64) -> Wide {
    let amount = amount % 128;
    if amount == 0 {
        a
    } else if amount < 64 {
        wide(a.low << amount, (a.high << amount) | (a.low >> (64 - amount)))
    } else if amount == 64 {
        wide(0, a.low)
    } else {
        wide(0, a.low << (amount - 64))
    }
}

fn right(a: Wide, amount: u64, is_signed: bool) -> Wide {
    let amount = amount % 128;
    let fill = if is_signed && is_negative(a) { u64::MAX } else { 0 };
    if amount == 0 {
        a
    } else if amount < 64 {
        wide((a.low >> amount) | (a.high << (64 - amount)), (a.high >> amount) | (fill << (64 - amount)))
    } else if amount == 64 {
        wide(a.high, fill)
    } else {
        wide((a.high >> (amount - 64)) | (fill << (128 - amount)), fill)
    }
}

/// The quotient and the remainder of unsigned numbers.
fn divided(a: Wide, b: Wide) -> (Wide, Wide) {
    if b == ZERO {
        // The program's division by zero is undefined, so anything may happen.
        return (ZERO, ZERO);
    }
    if a.high == 0 && b.high == 0 {
        return (wide(a.low / b.low, 0), wide(a.low % b.low, 0));
    }
    let (mut quotient, mut rest) = (ZERO, ZERO);
    let mut place = 128;
    while place > 0 {
        place -= 1;
        rest = left(rest, 1);
        let bit = if place >= 64 { (a.high >> (place - 64)) & 1 } else { (a.low >> place) & 1 };
        rest.low |= bit;
        if !below(rest, b) {
            rest = difference(rest, b);
            if place >= 64 {
                quotient.high |= 1 << (place - 64);
            } else {
                quotient.low |= 1 << place;
            }
        }
    }
    (quotient, rest)
}

fn magnitude(a: Wide) -> Wide {
    if is_negative(a) { negated(a) } else { a }
}

fn division(is_signed: bool, a: Wide, b: Wide) -> (Wide, Wide) {
    if !is_signed {
        return divided(a, b);
    }
    let (quotient, rest) = divided(magnitude(a), magnitude(b));
    let quotient = if is_negative(a) != is_negative(b) { negated(quotient) } else { quotient };
    let rest = if is_negative(a) { negated(rest) } else { rest };
    (quotient, rest)
}

/// A product, and whether it left the type's range.
fn checked_times(is_signed: bool, a: Wide, b: Wide) -> (Wide, bool) {
    let result = times(a, b);
    if a == ZERO || b == ZERO {
        return (result, false);
    }
    if !is_signed {
        let (back, _) = divided(result, a);
        return (result, back != b);
    }
    let (x, y) = (magnitude(a), magnitude(b));
    let size = times(x, y);
    let (back, _) = divided(size, x);
    let is_less = is_negative(a) != is_negative(b);
    // The magnitude may be 2^127 only for a negative product.
    let overflows = back != y || (is_negative(size) && !(is_less && size == wide(0, TOP)));
    (result, overflows)
}

fn checked_sum(is_signed: bool, a: Wide, b: Wide) -> (Wide, bool) {
    let result = sum(a, b);
    if !is_signed {
        return (result, below(result, a));
    }
    (result, is_negative(a) == is_negative(b) && is_negative(result) != is_negative(a))
}

fn checked_difference(is_signed: bool, a: Wide, b: Wide) -> (Wide, bool) {
    let result = difference(a, b);
    if !is_signed {
        return (result, below(a, b));
    }
    (result, is_negative(a) != is_negative(b) && is_negative(result) != is_negative(a))
}

fn store(out: u64, a: Wide) {
    put(out, a.low);
    put(out + 8, a.high);
}

pub fn wide_compare(is_signed: u64, a_low: u64, a_high: u64, b_low: u64, b_high: u64) -> i64 {
    compared(is_signed != 0, wide(a_low, a_high), wide(b_low, b_high))
}

pub fn wide_unary(operation: u64, is_signed: u64, low: u64, high: u64, out: u64) {
    let _ = is_signed;
    let a = wide(low, high);
    let result = match operation {
        0 => negated(a),
        1 => wide(!low, !high),
        2 => magnitude(a),
        3 => {
            let count = if high != 0 { high.leading_zeros() } else { 64 + low.leading_zeros() };
            wide(count as u64, 0)
        }
        4 => {
            let count = if low != 0 { low.trailing_zeros() } else { 64 + high.trailing_zeros() };
            wide(count as u64, 0)
        }
        5 => wide(ones(low) + ones(high), 0),
        6 => wide(crate::bits::swap_bytes(high, 64), crate::bits::swap_bytes(low, 64)),
        _ => wide(crate::bits::reverse_bits(high, 64), crate::bits::reverse_bits(low, 64)),
    };
    store(out, result);
}

fn ones(value: u64) -> u64 {
    let (mut count, mut rest) = (0, value);
    while rest != 0 {
        rest &= rest - 1;
        count += 1;
    }
    count
}

pub fn wide_binary(operation: u64, is_signed: u64, a_low: u64, a_high: u64, b_low: u64, b_high: u64, out: u64) {
    let is_signed = is_signed != 0;
    let (a, b) = (wide(a_low, a_high), wide(b_low, b_high));
    let result = match operation {
        0 => sum(a, b),
        1 => difference(a, b),
        2 => times(a, b),
        3 => division(is_signed, a, b).0,
        4 => division(is_signed, a, b).1,
        5 => wide(a.low & b.low, a.high & b.high),
        6 => wide(a.low | b.low, a.high | b.high),
        7 => wide(a.low ^ b.low, a.high ^ b.high),
        8 => wide(!(a.low & b.low), !(a.high & b.high)),
        9 => left(a, b.low),
        10 => right(a, b.low, is_signed),
        11 | 12 => {
            let amount = b.low % 128;
            let amount = if operation == 11 { amount } else { (128 - amount) % 128 };
            if amount == 0 {
                a
            } else {
                let (up, down) = (left(a, amount), right(a, 128 - amount, false));
                wide(up.low | down.low, up.high | down.high)
            }
        }
        13 => {
            if compared(is_signed, b, a) < 0 { b } else { a }
        }
        14 => {
            if compared(is_signed, b, a) > 0 { b } else { a }
        }
        15 => {
            let (result, overflows) = checked_sum(is_signed, a, b);
            if !overflows {
                result
            } else if is_signed && is_negative(a) {
                least(true)
            } else {
                greatest(is_signed)
            }
        }
        16 => {
            let (result, overflows) = checked_difference(is_signed, a, b);
            if !overflows {
                result
            } else if is_signed && !is_negative(a) {
                greatest(true)
            } else {
                least(is_signed)
            }
        }
        _ => {
            let (result, overflows) = checked_times(is_signed, a, b);
            if !overflows {
                result
            } else if is_signed && is_negative(a) != is_negative(b) {
                least(true)
            } else {
                greatest(is_signed)
            }
        }
    };
    store(out, result);
}

/// A cast between the two types of 128 bits that stops at the bounds.
pub fn wide_resign(from_signed: u64, low: u64, high: u64, out: u64) {
    let a = wide(low, high);
    let result = if !is_negative(a) {
        a
    } else if from_signed != 0 {
        ZERO
    } else {
        greatest(true)
    };
    store(out, result);
}

/// A cast from a float's bits that stops at the bounds, and gives zero for a NaN.
pub fn wide_from_float(bits: u64, to_signed: u64, out: u64) {
    let to_signed = to_signed != 0;
    let is_less = bits >> 63 != 0;
    let exponent = ((bits >> 52) & 0x7ff) as i64 - 1023;
    let fraction = bits & ((1 << 52) - 1);
    let result = if exponent == 1024 && fraction != 0 {
        ZERO
    } else if exponent < 0 {
        ZERO
    } else if is_less && !to_signed {
        ZERO
    } else if exponent >= if to_signed { 127 } else { 128 } {
        if is_less { least(true) } else { greatest(to_signed) }
    } else {
        let whole = wide(fraction | (1 << 52), 0);
        let size = if exponent >= 52 {
            left(whole, (exponent - 52) as u64)
        } else {
            right(whole, (52 - exponent) as u64, false)
        };
        if is_less { negated(size) } else { size }
    };
    store(out, result);
}

/// The bits of the nearest `f64`.
pub fn wide_to_float(low: u64, high: u64, is_signed: u64) -> u64 {
    let a = wide(low, high);
    let is_less = is_signed != 0 && is_negative(a);
    let size = if is_less { negated(a) } else { a };
    let sign = if is_less { TOP } else { 0 };
    if size.high == 0 {
        let float: f64 = size.low as f64;
        return sign | float.to_bits();
    }
    // The top 64 bits, with a one below them if any lower bit is set, round as the whole would.
    let shift = 64 - size.high.leading_zeros() as u64;
    let top = right(size, shift, false).low;
    let lost = left(size, 128 - shift);
    let sticky = if lost != ZERO { 1 } else { 0 };
    let float: f64 = (top | sticky) as f64;
    let scale: f64 = f64::from_bits((1023 + shift) << 52);
    sign | (float * scale).to_bits()
}

/// The low word of the nearest value of an integer type of up to 64 bits.
pub fn wide_saturate(low: u64, high: u64, is_signed: u64, to_bits: u64, to_signed: u64) -> u64 {
    let to_signed = to_signed != 0;
    let most = if to_signed {
        (1 << (to_bits - 1)) - 1
    } else if to_bits == 64 {
        u64::MAX
    } else {
        (1 << to_bits) - 1
    };
    if is_signed != 0 && high >> 63 != 0 {
        if !to_signed {
            return 0;
        }
        let least = !most;
        return if high != u64::MAX || (low as i64) < (least as i64) { least } else { low };
    }
    if high != 0 || low > most { most } else { low }
}

fn fits(value: i64, is_signed: bool, bits: u64) -> bool {
    // Nothing here may be checked arithmetic, which is compiled to a call of `wide_pair`.
    if is_signed {
        let bound = 1u64 << sub(bits, 1);
        add(value as u64, bound) < (bound << 1)
    } else {
        (value as u64) < (1u64 << bits)
    }
}

/// Arithmetic with two results on integers of up to 64 bits, which come extended to 64. The
/// operations are a sum (0), a difference (1) and a product (2), each with whether it overflowed, and
/// a product (3) and one without carries (4), each as a low and a high half.
pub fn wide_pair(operation: u64, is_signed: u64, bits: u64, a: u64, b: u64, c: u64, d: u64, out: u64) {
    let is_signed = is_signed != 0;
    let (first, second) = if bits < 64 {
        narrow_pair(operation, is_signed, bits, a, b, c, d)
    } else {
        word_pair(operation, is_signed, a, b, c, d)
    };
    put(out, first);
    put(add(out, 8), second);
}

fn narrow_pair(operation: u64, is_signed: bool, bits: u64, a: u64, b: u64, c: u64, d: u64) -> (u64, u64) {
    match operation {
        0 => {
            let result = add(add(a, b), c);
            (result, !fits(result as i64, is_signed, bits) as u64)
        }
        1 => {
            let result = sub(sub(a, b), c);
            (result, !fits(result as i64, is_signed, bits) as u64)
        }
        2 => {
            let result = mul(a, b);
            (result, !fits(result as i64, is_signed, bits) as u64)
        }
        3 => {
            let result = add(add(mul(a, b), c), d);
            let high = if is_signed { ((result as i64) >> bits) as u64 } else { result >> bits };
            (result, high)
        }
        _ => {
            let result = carryless(a, b).0;
            (result, result >> bits)
        }
    }
}

fn word_pair(operation: u64, is_signed: bool, a: u64, b: u64, c: u64, d: u64) -> (u64, u64) {
    match operation {
        0 | 1 => {
            let (x, y, carry) = (extend(is_signed, a), extend(is_signed, b), wide(c, 0));
            let exact = if operation == 0 { sum(sum(x, y), carry) } else { difference(difference(x, y), carry) };
            (exact.low, (exact != extend(is_signed, exact.low)) as u64)
        }
        2 => {
            let (low, high) = product(a, b);
            if is_signed {
                let high = signed_high(a, b, high);
                (low, (wide(low, high) != extend(true, low)) as u64)
            } else {
                (low, (high != 0) as u64)
            }
        }
        3 => {
            let (low, high) = product(a, b);
            let high = if is_signed { signed_high(a, b, high) } else { high };
            let exact = sum(sum(wide(low, high), extend(is_signed, c)), extend(is_signed, d));
            (exact.low, exact.high)
        }
        _ => carryless(a, b),
    }
}

fn extend(is_signed: bool, value: u64) -> Wide {
    wide(value, if is_signed && value >> 63 != 0 { u64::MAX } else { 0 })
}

/// The same on 128 bits, where the second result starts at the third word. A wide product of 128
/// bits isn't supported.
pub fn wide_pair128(
    operation: u64,
    is_signed: u64,
    bits: u64,
    a_low: u64,
    a_high: u64,
    b_low: u64,
    b_high: u64,
    carry: u64,
    out: u64,
) {
    let _ = bits;
    let is_signed = is_signed != 0;
    let (a, b) = (wide(a_low, a_high), wide(b_low, b_high));
    let (result, overflows) = match operation {
        0 => {
            let (first, one) = checked_sum(is_signed, a, b);
            let (second, other) = checked_sum(is_signed, first, wide(carry, 0));
            (second, one != other)
        }
        1 => {
            let (first, one) = checked_difference(is_signed, a, b);
            let (second, other) = checked_difference(is_signed, first, wide(carry, 0));
            (second, one != other)
        }
        2 => checked_times(is_signed, a, b),
        _ => {
            unsafe {
                proc_exit(133);
            }
            (ZERO, false)
        }
    };
    store(out, result);
    put(out + 16, overflows as u64);
    put(out + 24, 0);
}
