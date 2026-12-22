// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Linear memory by address. The backend leaves the first 1024 bytes unused, and this crate keeps
//! what it needs there, since a program has one thread and no call here runs inside another.

use crate::raw;

/// Where WASI writes a call's result.
pub const RESULT: u64 = 24;
/// One vector of bytes to read or to write: an address and a size, of 32 bits each.
pub const VECTOR: u64 = 16;
/// What a preopened folder is.
pub const PRESTAT: u64 = 32;
/// A subscription to a clock, and then the event that answers it.
pub const SUBSCRIPTION: u64 = 64;
pub const EVENT: u64 = 112;
/// WASI's description of a file.
pub const FILESTAT: u64 = 144;
/// The name of a preopened folder.
pub const NAME: u64 = 256;
pub const NAME_SIZE: u64 = 256;
/// The first free block of pages.
pub const FREE: u64 = 512;
/// The sizes of the arguments and of the environment.
pub const SIZES: u64 = 520;

fn pointer<T>(address: u64) -> *mut T {
    unsafe { raw::with_addr(core::ptr::null_mut::<T>(), address as usize) }
}

pub fn get(address: u64) -> u64 {
    unsafe { raw::load_unaligned(pointer::<u64>(address)) }
}

pub fn put(address: u64, value: u64) {
    unsafe { raw::store_unaligned(pointer::<u64>(address), value) }
}

pub fn get32(address: u64) -> u64 {
    unsafe { raw::load_unaligned(pointer::<u32>(address)) as u64 }
}

pub fn put32(address: u64, value: u64) {
    unsafe { raw::store_unaligned(pointer::<u32>(address), value as u32) }
}

pub fn get8(address: u64) -> u64 {
    unsafe { raw::load_unaligned(pointer::<u8>(address)) as u64 }
}

pub fn put8(address: u64, value: u64) {
    unsafe { raw::store_unaligned(pointer::<u8>(address), value as u8) }
}

pub fn fill(address: u64, size: u64) {
    unsafe { raw::fill_bytes(pointer::<u8>(address), 0, size as usize) }
}

pub fn copy(target: u64, source: u64, size: u64) {
    unsafe { raw::copy_bytes(pointer::<u8>(target), pointer::<u8>(source), size as usize) }
}
