// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Linux's system calls on sockets, over WasmEdge's sockets. Those are an extension of WASI preview
//! 1, so a program that opens a socket runs only on a host that has them.
//!
//! WasmEdge takes an address as its 4 or 16 bytes and a port apart from it. Linux takes a `sockaddr`:
//! the family, the port in the network's order, and then the address, after 4 more bytes if it is of
//! IPv6.

use crate::calls::{EINVAL, failed};
use crate::memory::{RESULT, VECTOR, fill, get8, get32, put8, put32};
use crate::pages::{map_pages, unmap_pages};
use crate::raw;

const EAFNOSUPPORT: i64 = 97;
const ENOMEM: i64 = 12;
const AF_INET: u64 = 2;
const AF_INET6: u64 = 10;
/// An address for WasmEdge: where its bytes are, and how many.
const ADDRESS: u64 = 40;
/// Two more results.
const SECOND: u64 = 48;
const THIRD: u64 = 56;
const BYTES: u64 = 544;
const OPTION: u64 = 560;

pub fn linux_socket(family: u64, kind: u64, protocol: u64) -> i64 {
    let _ = protocol;
    let family = match family {
        AF_INET => 1,
        AF_INET6 => 2,
        _ => return -EAFNOSUPPORT,
    };
    let stream = match kind & 15 {
        1 => 2,
        2 => 1,
        _ => return -EINVAL,
    };
    let error = unsafe { raw::sock_open(family, stream, RESULT as usize) };
    if error != 0 {
        return failed(error);
    }
    let file = get32(RESULT);
    if kind & 0o4000 != 0 {
        unsafe {
            raw::fd_fdstat_set_flags(file as usize, 4);
        }
    }
    file as i64
}

/// Sets up `ADDRESS` from a `sockaddr`, and gives the port.
fn from_linux(address: u64, size: u64) -> Result<u64, i64> {
    if size < 16 {
        return Err(-EINVAL);
    }
    let family = get8(address) | (get8(address + 1) << 8);
    let port = (get8(address + 2) << 8) | get8(address + 3);
    match family {
        AF_INET => {
            put32(ADDRESS, address + 4);
            put32(ADDRESS + 4, 4);
        }
        AF_INET6 if size >= 28 => {
            put32(ADDRESS, address + 8);
            put32(ADDRESS + 4, 16);
        }
        _ => return Err(-EAFNOSUPPORT),
    }
    Ok(port)
}

/// Writes a `sockaddr` for the bytes at `BYTES`, if the caller gave room for one.
fn to_linux(kind: u64, port: u64, address: u64, size_at: u64) {
    if address == 0 || size_at == 0 {
        return;
    }
    let room = get32(size_at);
    let is_narrow = kind == 4 || kind == 1;
    let size = if is_narrow { 16 } else { 28 };
    if room >= size {
        fill(address, size);
        put8(address, if is_narrow { AF_INET } else { AF_INET6 });
        put8(address + 2, port >> 8);
        put8(address + 3, port & 255);
        let (start, count) = if is_narrow { (address + 4, 4) } else { (address + 8, 16) };
        let mut index = 0;
        while index < count {
            put8(start + index, get8(BYTES + index));
            index += 1;
        }
    }
    put32(size_at, size);
}

pub fn linux_bind(file: u64, address: u64, size: u64) -> i64 {
    match from_linux(address, size) {
        Ok(port) => unsafe { failed(raw::sock_bind(file as usize, ADDRESS as usize, port as usize)) },
        Err(error) => error,
    }
}

pub fn linux_connect(file: u64, address: u64, size: u64) -> i64 {
    match from_linux(address, size) {
        Ok(port) => unsafe { failed(raw::sock_connect(file as usize, ADDRESS as usize, port as usize)) },
        Err(error) => error,
    }
}

pub fn linux_listen(file: u64, backlog: u64) -> i64 {
    unsafe { failed(raw::sock_listen(file as usize, backlog as usize)) }
}

fn name(file: u64, address: u64, size_at: u64, of_peer: bool) -> i64 {
    fill(BYTES, 16);
    put32(ADDRESS, BYTES);
    put32(ADDRESS + 4, 16);
    let (file, at, kind, port) = (file as usize, ADDRESS as usize, SECOND as usize, THIRD as usize);
    let error = unsafe {
        if of_peer {
            raw::sock_getpeeraddr(file, at, kind, port)
        } else {
            raw::sock_getlocaladdr(file, at, kind, port)
        }
    };
    if error != 0 {
        return failed(error);
    }
    to_linux(get32(SECOND), get32(THIRD), address, size_at);
    0
}

pub fn linux_getsockname(file: u64, address: u64, size_at: u64) -> i64 {
    name(file, address, size_at, false)
}

pub fn linux_getpeername(file: u64, address: u64, size_at: u64) -> i64 {
    name(file, address, size_at, true)
}

pub fn linux_accept4(file: u64, address: u64, size_at: u64, flags: u64) -> i64 {
    let error = unsafe { raw::sock_accept(file as usize, RESULT as usize) };
    if error != 0 {
        return failed(error);
    }
    let accepted = get32(RESULT);
    if flags & 0o4000 != 0 {
        unsafe {
            raw::fd_fdstat_set_flags(accepted as usize, 4);
        }
    }
    if address != 0 && name(accepted, address, size_at, true) != 0 {
        // The peer may be gone already, which leaves its address unknown.
        put32(size_at, 0);
    }
    accepted as i64
}

pub fn linux_accept(file: u64, address: u64, size_at: u64) -> i64 {
    linux_accept4(file, address, size_at, 0)
}

pub fn linux_accept4_no_address(file: u64, address: u64, size_at: u64, flags: u64) -> i64 {
    let _ = (address, size_at);
    linux_accept4(file, 0, 0, flags)
}

pub fn linux_shutdown(file: u64, how: u64) -> i64 {
    if how > 2 {
        return -EINVAL;
    }
    unsafe { failed(raw::sock_shutdown(file as usize, (how + 1) as usize)) }
}

pub fn linux_recvfrom_no_address(file: u64, buffer: u64, size: u64, flags: u64, address: u64) -> i64 {
    let _ = address;
    put32(VECTOR, buffer);
    put32(VECTOR + 4, size);
    // Linux's `MSG_PEEK` is 2 and `MSG_WAITALL` is 0x100, and WASI's are 1 and 2.
    let flags = ((flags >> 1) & 1) | ((flags >> 7) & 2);
    let error = unsafe {
        raw::sock_recv(file as usize, VECTOR as usize, 1, flags as usize, RESULT as usize, SECOND as usize)
    };
    if error != 0 { failed(error) } else { get32(RESULT) as i64 }
}

pub fn linux_recvfrom(file: u64, buffer: u64, size: u64, flags: u64, address: u64, size_at: u64) -> i64 {
    let received = linux_recvfrom_no_address(file, buffer, size, flags, 0);
    if received >= 0 && address != 0 && name(file, address, size_at, true) != 0 {
        put32(size_at, 0);
    }
    received
}

pub fn linux_sendto(file: u64, bytes: u64, size: u64, flags: u64, address: u64, address_size: u64) -> i64 {
    let _ = flags;
    if address != 0 && address_size != 0 {
        // Only a connected socket sends, so first connect a datagram socket to where it sends.
        let error = linux_connect(file, address, address_size);
        if error != 0 {
            return error;
        }
    }
    put32(VECTOR, bytes);
    put32(VECTOR + 4, size);
    let error = unsafe { raw::sock_send(file as usize, VECTOR as usize, 1, 0, RESULT as usize) };
    if error != 0 { failed(error) } else { get32(RESULT) as i64 }
}

/// Sets one of the options that WasmEdge has, by its number there.
fn set(file: u64, option: u64, value: u64, size: u64) -> i64 {
    if size < 4 {
        return -EINVAL;
    }
    put32(OPTION, get32(value));
    unsafe { failed(raw::sock_setsockopt(file as usize, 0, option as usize, OPTION as usize, 4)) }
}

pub fn linux_setsockopt_reuseaddr(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (level, option);
    set(file, 0, value, size)
}

pub fn linux_setsockopt_broadcast(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (level, option);
    set(file, 4, value, size)
}

pub fn linux_setsockopt_keepalive(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (level, option);
    set(file, 7, value, size)
}

/// Nagle's algorithm can't be turned off here, which only delays small writes.
pub fn linux_setsockopt_nodelay(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (file, level, option, value, size);
    0
}

pub fn linux_setsockopt_reuseport(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (file, level, option, value, size);
    0
}

/// The error that a socket holds, which WasmEdge's option 2 is.
pub fn linux_getsockopt_error(file: u64, level: u64, option: u64, value: u64, size_at: u64) -> i64 {
    let _ = (level, option);
    put32(OPTION, 0);
    put32(SECOND, 4);
    let error = unsafe { raw::sock_getsockopt(file as usize, 0, 2, OPTION as usize, SECOND as usize) };
    if error != 0 {
        return failed(error);
    }
    put32(value, get32(OPTION));
    put32(size_at, 4);
    0
}

/// Whether a file blocks. The argument points to an `int` that is nonzero for a file that doesn't.
pub fn linux_ioctl_fionbio(file: u64, request: u64, value: u64) -> i64 {
    let _ = request;
    let flags = if get32(value) != 0 { 4 } else { 0 };
    unsafe { failed(raw::fd_fdstat_set_flags(file as usize, flags)) }
}

const POLLIN: u64 = 1;
const POLLOUT: u64 = 4;
const POLLERR: u64 = 8;

/// Waits until one of some files can be read or written, or for a number of milliseconds. An entry
/// is a file, the events that are asked about, and those that happened, of 16 bits each.
pub fn linux_poll(entries: u64, count: u64, timeout: u64) -> i64 {
    let timeout = timeout as u32 as i32;
    if count > 64 {
        return -EINVAL;
    }
    let room = map_pages(8192);
    if room == 0 {
        return -ENOMEM;
    }
    let events = room + 4096;
    let mut asked = 0;
    let mut index = 0;
    while index < count {
        let entry = entries + index * 8;
        let file = get32(entry);
        let wanted = get8(entry + 4);
        put8(entry + 6, 0);
        put8(entry + 7, 0);
        if file >> 31 == 0 {
            for (event, kind) in [(POLLIN, 1), (POLLOUT, 2)] {
                if wanted & event != 0 {
                    let subscription = room + asked * 48;
                    crate::memory::put(subscription, index);
                    put8(subscription + 8, kind);
                    put32(subscription + 16, file);
                    asked += 1;
                }
            }
        }
        index += 1;
    }
    if timeout >= 0 {
        let subscription = room + asked * 48;
        crate::memory::put(subscription, u64::MAX);
        put8(subscription + 8, 0);
        put32(subscription + 16, 1);
        crate::memory::put(subscription + 24, timeout as u64 * 1_000_000);
        asked += 1;
    }
    if asked == 0 {
        unmap_pages(room, 8192);
        return 0;
    }
    let error = unsafe { raw::poll_oneoff(room as usize, events as usize, asked as usize, RESULT as usize) };
    let mut ready = 0;
    if error == 0 {
        let happened = get32(RESULT);
        index = 0;
        while index < happened {
            let event = events + index * 32;
            let entry = crate::memory::get(event);
            if entry != u64::MAX {
                let at = entries + entry * 8 + 6;
                let failure = get8(event + 8) | get8(event + 9);
                let bit = if failure != 0 {
                    POLLERR
                } else if get8(event + 10) == 1 {
                    POLLIN
                } else {
                    POLLOUT
                };
                if get8(at) == 0 {
                    ready += 1;
                }
                put8(at, get8(at) | bit);
            }
            index += 1;
        }
    }
    unmap_pages(room, 8192);
    if error != 0 { failed(error) } else { ready }
}

/// A timeout is two `i64`s on both sides: seconds, and then microseconds.
fn set_timeout(file: u64, option: u64, value: u64, size: u64) -> i64 {
    if size < 16 {
        return -EINVAL;
    }
    unsafe { failed(raw::sock_setsockopt(file as usize, 0, option as usize, value as usize, 16)) }
}

fn get(file: u64, option: u64, value: u64, size_at: u64, size: u64) -> i64 {
    if get32(size_at) < size {
        return -EINVAL;
    }
    put32(SECOND, size);
    fill(value, size);
    let error = unsafe { raw::sock_getsockopt(file as usize, 0, option as usize, value as usize, SECOND as usize) };
    if error != 0 {
        return failed(error);
    }
    put32(size_at, size);
    0
}

pub fn linux_setsockopt_rcvtimeo(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (level, option);
    set_timeout(file, 11, value, size)
}

pub fn linux_setsockopt_sndtimeo(file: u64, level: u64, option: u64, value: u64, size: u64) -> i64 {
    let _ = (level, option);
    set_timeout(file, 12, value, size)
}

pub fn linux_getsockopt_rcvtimeo(file: u64, level: u64, option: u64, value: u64, size_at: u64) -> i64 {
    let _ = (level, option);
    get(file, 11, value, size_at, 16)
}

pub fn linux_getsockopt_sndtimeo(file: u64, level: u64, option: u64, value: u64, size_at: u64) -> i64 {
    let _ = (level, option);
    get(file, 12, value, size_at, 16)
}

pub fn linux_getsockopt_broadcast(file: u64, level: u64, option: u64, value: u64, size_at: u64) -> i64 {
    let _ = (level, option);
    get(file, 4, value, size_at, 4)
}
