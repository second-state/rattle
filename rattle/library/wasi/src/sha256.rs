// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! The two vector operations of SHA-256 (FIPS 180-4, section 6.2.2), on vectors in memory whose
//! lanes are `u32`s. A word here is in the low half of a `u64`.

use crate::memory::{get32, put32};

const LOW: u64 = 0xffff_ffff;

fn rotate(word: u64, by: u64) -> u64 {
    ((word >> by) | (word << (32 - by))) & LOW
}

/// Four rounds. `state` has the eight variables, and `sums` has each round's constant plus its word.
pub fn sha256_rounds(out: u64, state: u64, sums: u64) {
    let mut a = get32(state);
    let mut b = get32(state + 4);
    let mut c = get32(state + 8);
    let mut d = get32(state + 12);
    let mut e = get32(state + 16);
    let mut f = get32(state + 20);
    let mut g = get32(state + 24);
    let mut h = get32(state + 28);
    let mut index = 0;
    while index < 4 {
        let sum = get32(sums + index * 4);
        let big_sigma0 = rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22);
        let big_sigma1 = rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25);
        let choice = (e & f) ^ ((e ^ LOW) & g);
        let majority = (a & b) ^ (a & c) ^ (b & c);
        let temp1 = (h + big_sigma1 + choice + sum) & LOW;
        let temp2 = (big_sigma0 + majority) & LOW;
        h = g;
        g = f;
        f = e;
        e = (d + temp1) & LOW;
        d = c;
        c = b;
        b = a;
        a = (temp1 + temp2) & LOW;
        index += 1;
    }
    put32(out, a);
    put32(out + 4, b);
    put32(out + 8, c);
    put32(out + 12, d);
    put32(out + 16, e);
    put32(out + 20, f);
    put32(out + 24, g);
    put32(out + 28, h);
}

/// A word of the schedule, from those 2, 7, 15 and 16 before it.
fn next(w2: u64, w7: u64, w15: u64, w16: u64) -> u64 {
    let small_sigma0 = rotate(w15, 7) ^ rotate(w15, 18) ^ (w15 >> 3);
    let small_sigma1 = rotate(w2, 17) ^ rotate(w2, 19) ^ (w2 >> 10);
    (small_sigma1 + w7 + small_sigma0 + w16) & LOW
}

/// The four words that follow the sixteen at `words`.
pub fn sha256_schedule(out: u64, words: u64) {
    let first = next(get32(words + 56), get32(words + 36), get32(words + 4), get32(words));
    let second = next(get32(words + 60), get32(words + 40), get32(words + 8), get32(words + 4));
    let third = next(first, get32(words + 44), get32(words + 12), get32(words + 8));
    let fourth = next(second, get32(words + 48), get32(words + 16), get32(words + 12));
    put32(out, first);
    put32(out + 4, second);
    put32(out + 8, third);
    put32(out + 12, fourth);
}
