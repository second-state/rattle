// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Pages, as the page intrinsics give them. Memory only grows, so pages that are given back go on a
//! list, which is in the order of their addresses and merges neighbours. A free block starts with
//! the address of the next one and its own size.

use crate::memory::{FREE, copy, fill, get, put};
use crate::raw;

const PAGE: u64 = 4096;
const WASM_PAGE: u64 = 65536;
/// Memory grows by at least this much at a time.
const STEP: u64 = 16 * WASM_PAGE;
const MOST: u64 = 1 << 32;

fn rounded(size: u64) -> u64 {
    (size + (PAGE - 1)) / PAGE * PAGE
}

fn grow(size: u64) -> u64 {
    let pages = (size + (WASM_PAGE - 1)) / WASM_PAGE;
    let before = unsafe { raw::memory_grow(pages as usize) };
    if before < 0 { 0 } else { before as u64 * WASM_PAGE }
}

/// Gives zeroed pages, or null if there is no room.
pub fn map_pages(size: u64) -> u64 {
    if size == 0 || size > MOST {
        return 0;
    }
    let size = rounded(size);
    let mut link = FREE;
    loop {
        let block = get(link);
        if block == 0 {
            break;
        }
        let have = get(block + 8);
        if have >= size {
            let next = get(block);
            if have == size {
                put(link, next);
            } else {
                let rest = block + size;
                put(rest, next);
                put(rest + 8, have - size);
                put(link, rest);
            }
            fill(block, size);
            return block;
        }
        link = block;
    }
    let mut wanted = if size < STEP { STEP } else { size };
    let mut start = grow(wanted);
    if start == 0 && wanted > size {
        wanted = size;
        start = grow(wanted);
    }
    if start == 0 {
        return 0;
    }
    let got = (wanted + (WASM_PAGE - 1)) / WASM_PAGE * WASM_PAGE;
    if got > size {
        release(start + size, got - size);
    }
    start
}

fn release(start: u64, size: u64) {
    let mut link = FREE;
    loop {
        let block = get(link);
        if block == 0 || block > start {
            break;
        }
        link = block;
    }
    let next = get(link);
    let mut size = size;
    let mut after = next;
    if next != 0 && start + size == next {
        size += get(next + 8);
        after = get(next);
    }
    if link != FREE && link + get(link + 8) == start {
        put(link + 8, get(link + 8) + size);
        put(link, after);
    } else {
        put(start, after);
        put(start + 8, size);
        put(link, start);
    }
}

pub fn unmap_pages(start: u64, size: u64) {
    if start == 0 || size == 0 {
        return;
    }
    release(start, rounded(size));
}

/// Moves pages to a block of another size, or gives null and changes nothing.
pub fn remap_pages(start: u64, size: u64, new_size: u64) -> u64 {
    if start == 0 || new_size == 0 {
        return 0;
    }
    let (old, new) = (rounded(size), rounded(new_size));
    if new == old {
        return start;
    }
    if new < old {
        release(start + new, old - new);
        return start;
    }
    let moved = map_pages(new);
    if moved == 0 {
        return 0;
    }
    copy(moved, start, old);
    release(start, old);
    moved
}
