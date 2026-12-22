// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! What the `wasm32-wasi` target needs at run time, written in Rattle and compiled with the program.
//!
//! The WebAssembly backend calls these functions by name, with every argument as a `u64`:
//!
//! - `start` runs before `main`, and records the arguments and the environment.
//! - `linux_NAME` answers the system call `NAME` as Linux would, by calling WASI preview 1. The
//!   library asks for Linux's calls on every target, and a call with no function here gives `ENOSYS`.
//! - Sockets go to WasmEdge's extension of WASI, so `std::net` works there: see `sockets.rs`.
//! - `map_pages`, `unmap_pages` and `remap_pages` are the page intrinsics, over `memory.grow`.
//! - The rest is arithmetic that WebAssembly has no instruction for, such as on 128 bits.
//!
//! Nothing here may use a 128-bit integer, a byte swap or a bit reversal, since the backend would
//! call this crate to compute it.

mod bits;
mod calls;
mod files;
mod fused;
mod memory;
mod pages;
mod raw;
mod sha256;
mod sockets;
mod wide;

pub use crate::bits::{
    bit_deposit, bit_extract, carryless_mul, compare_bytes, float_remainder, funnel, reverse_bits, saturating64,
    swap_bytes,
};
pub use crate::calls::{
    linux_clock_getres, linux_clock_gettime, linux_clock_nanosleep, linux_exit_group, linux_getpid,
    linux_getegid, linux_geteuid, linux_getgid, linux_getppid, linux_sched_getaffinity, linux_getrandom, linux_gettid, linux_gettimeofday,
    linux_getuid, linux_umask, linux_uname, wait, linux_nanosleep, linux_sched_yield, linux_time, report, start,
};
pub use crate::files::{
    linux_access, linux_chdir, linux_close, linux_dup2, linux_dup3, linux_link, linux_linkat, linux_readlink, linux_readlinkat, linux_symlink,
    linux_symlinkat, linux_fcntl_getfd, linux_fcntl_getfl, linux_fcntl_setfd, linux_preadv, linux_pwritev,
    linux_readv, linux_sync, linux_writev, linux_faccessat, linux_faccessat2, linux_fdatasync, linux_fstat, linux_fsync,
    linux_ftruncate, linux_getcwd, linux_getdents64, linux_statx, linux_ioctl_tcgets, linux_lseek, linux_lstat, linux_mkdir, linux_mkdirat,
    linux_newfstatat, linux_open, linux_openat, linux_pread64, linux_pwrite64, linux_read, linux_rename,
    linux_renameat, linux_renameat2, linux_rmdir, linux_stat, linux_unlink, linux_unlinkat, linux_write,
};
pub use crate::fused::{fused32, fused64};
pub use crate::pages::{map_pages, remap_pages, unmap_pages};
pub use crate::sha256::{sha256_rounds, sha256_schedule};
pub use crate::sockets::{
    linux_accept, linux_accept4, linux_accept4_no_address, linux_bind, linux_connect, linux_getpeername,
    linux_getsockname, linux_getsockopt_broadcast, linux_getsockopt_error, linux_getsockopt_rcvtimeo,
    linux_getsockopt_sndtimeo, linux_setsockopt_rcvtimeo, linux_setsockopt_sndtimeo, linux_ioctl_fionbio, linux_listen, linux_poll, linux_recvfrom,
    linux_recvfrom_no_address, linux_sendto, linux_setsockopt_broadcast, linux_setsockopt_keepalive,
    linux_setsockopt_nodelay, linux_setsockopt_reuseaddr, linux_setsockopt_reuseport, linux_shutdown,
    linux_socket,
};
pub use crate::wide::{
    wide_binary, wide_compare, wide_from_float, wide_pair, wide_pair128, wide_resign, wide_saturate,
    wide_to_float, wide_unary,
};
