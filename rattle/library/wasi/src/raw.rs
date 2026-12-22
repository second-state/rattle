// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! What the rest of this crate is written with: a few of `core`'s operations, and the functions
//! that the backend supplies, which are WASI's imports and WebAssembly's memory instructions.
//!
//! Only the standard library can declare an intrinsic or a system call, so each supplied function
//! is written here with a body that never returns. The backend knows the functions of this module
//! by their names, and gives each the instructions it stands for instead of compiling that body.
//! Their arguments and results are all words: an import takes the low 32 bits of each where WASI
//! has an `i32`, and gives its `errno`.

pub use core::operations::{addr, copy_bytes, inputs, load_unaligned, store_unaligned, with_addr};

pub fn add(left: u64, right: u64) -> u64 {
    left.wrapping_add(right)
}

pub fn sub(left: u64, right: u64) -> u64 {
    left.wrapping_sub(right)
}

pub fn mul(left: u64, right: u64) -> u64 {
    left.wrapping_mul(right)
}

pub unsafe fn fill_bytes(target: *mut u8, value: u8, bytes: usize) {
    unsafe {
        memory_fill(addr(target), value as usize, bytes);
    }
}

/// What a supplied function has for a body.
fn supplied() -> isize {
    loop {}
}

pub unsafe fn memory_fill(target: usize, value: usize, bytes: usize) -> isize {
    supplied()
}

pub unsafe fn memory_grow(pages: usize) -> isize {
    supplied()
}

pub unsafe fn memory_size() -> isize {
    supplied()
}

pub unsafe fn proc_exit(status: usize) -> isize {
    supplied()
}

pub unsafe fn fd_write(file: usize, vectors: usize, count: usize, written: usize) -> isize {
    supplied()
}

pub unsafe fn fd_read(file: usize, vectors: usize, count: usize, read: usize) -> isize {
    supplied()
}

pub unsafe fn fd_pwrite(file: usize, vectors: usize, count: usize, offset: usize, written: usize) -> isize {
    supplied()
}

pub unsafe fn fd_pread(file: usize, vectors: usize, count: usize, offset: usize, read: usize) -> isize {
    supplied()
}

pub unsafe fn fd_close(file: usize) -> isize {
    supplied()
}

pub unsafe fn fd_seek(file: usize, offset: usize, whence: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn fd_sync(file: usize) -> isize {
    supplied()
}

pub unsafe fn fd_datasync(file: usize) -> isize {
    supplied()
}

pub unsafe fn fd_fdstat_get(file: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn fd_filestat_get(file: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn fd_filestat_set_size(file: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn fd_prestat_get(file: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn fd_prestat_dir_name(file: usize, name: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn path_open(
    folder: usize,
    lookup: usize,
    path: usize,
    path_size: usize,
    open: usize,
    rights: usize,
    inherited: usize,
    flags: usize,
    result: usize,
) -> isize {
    supplied()
}

pub unsafe fn path_filestat_get(folder: usize, lookup: usize, path: usize, path_size: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn path_unlink_file(folder: usize, path: usize, path_size: usize) -> isize {
    supplied()
}

pub unsafe fn path_create_directory(folder: usize, path: usize, path_size: usize) -> isize {
    supplied()
}

pub unsafe fn path_remove_directory(folder: usize, path: usize, path_size: usize) -> isize {
    supplied()
}

pub unsafe fn path_rename(
    folder: usize,
    path: usize,
    path_size: usize,
    new_folder: usize,
    new_path: usize,
    new_path_size: usize,
) -> isize {
    supplied()
}

pub unsafe fn args_sizes_get(count: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn args_get(pointers: usize, strings: usize) -> isize {
    supplied()
}

pub unsafe fn environ_sizes_get(count: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn environ_get(pointers: usize, strings: usize) -> isize {
    supplied()
}

pub unsafe fn clock_time_get(clock: usize, precision: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn random_get(buffer: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn sched_yield() -> isize {
    supplied()
}

pub unsafe fn poll_oneoff(subscriptions: usize, events: usize, count: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn fd_fdstat_set_flags(file: usize, flags: usize) -> isize {
    supplied()
}

// ---- WasmEdge's sockets

pub unsafe fn sock_open(family: usize, kind: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn sock_bind(file: usize, address: usize, port: usize) -> isize {
    supplied()
}

pub unsafe fn sock_listen(file: usize, backlog: usize) -> isize {
    supplied()
}

pub unsafe fn sock_accept(file: usize, result: usize) -> isize {
    supplied()
}

pub unsafe fn sock_connect(file: usize, address: usize, port: usize) -> isize {
    supplied()
}

pub unsafe fn sock_recv(file: usize, vectors: usize, count: usize, flags: usize, received: usize, out_flags: usize) -> isize {
    supplied()
}

pub unsafe fn sock_send(file: usize, vectors: usize, count: usize, flags: usize, sent: usize) -> isize {
    supplied()
}

pub unsafe fn sock_shutdown(file: usize, how: usize) -> isize {
    supplied()
}

pub unsafe fn sock_getpeeraddr(file: usize, address: usize, kind: usize, port: usize) -> isize {
    supplied()
}

pub unsafe fn sock_getlocaladdr(file: usize, address: usize, kind: usize, port: usize) -> isize {
    supplied()
}

pub unsafe fn sock_setsockopt(file: usize, level: usize, option: usize, value: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn sock_getsockopt(file: usize, level: usize, option: usize, value: usize, size: usize) -> isize {
    supplied()
}

pub unsafe fn fd_readdir(file: usize, buffer: usize, size: usize, cookie: usize, used: usize) -> isize {
    supplied()
}

pub unsafe fn path_readlink(folder: usize, path: usize, path_size: usize, buffer: usize, room: usize, used: usize) -> isize {
    supplied()
}

pub unsafe fn path_symlink(target: usize, target_size: usize, folder: usize, path: usize, path_size: usize) -> isize {
    supplied()
}

pub unsafe fn path_link(
    folder: usize,
    flags: usize,
    path: usize,
    path_size: usize,
    new_folder: usize,
    new_path: usize,
    new_size: usize,
) -> isize {
    supplied()
}
