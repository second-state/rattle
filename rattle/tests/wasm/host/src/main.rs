// SPDX-License-Identifier: Apache-2.0

//! Calls each function that WasmEdge has in `wasi_snapshot_preview1`, by way of the runtime's declarations,
//! and prints what it gives. `tests/wasm/host.sh` runs this with two arguments, a variable, a directory as
//! `/scratch`, and that directory's path on the host in `HOST_SCRATCH`, for the sockets of the `AF_UNIX`
//! family.

use std::io::Write;
use wasi::{calls, host};

/// Memory that the host reads and writes, by offsets. A word keeps every offset that is a multiple of 8
/// aligned.
struct Memory {
    words: Vec<u64>,
}

/// Results.
const OUT: usize = 0;
/// A buffer's address and size, and those of a second one.
const VECTOR: usize = 64;
/// An address for a socket: where its bytes are and how many there are.
const ADDRESS: usize = 96;
/// Those bytes.
const STORAGE: usize = 128;
const TEXT: usize = 512;
const SECOND_TEXT: usize = 768;
const DATA: usize = 1024;
const LARGE: usize = 4096;
const SIZE: usize = LARGE + 1024 * 16;

impl Memory {
    fn new() -> Memory {
        Memory { words: vec![0; SIZE / 8] }
    }

    fn at(&self, offset: usize) -> u32 {
        (self.words.as_ptr().addr() + offset) as u32
    }

    fn byte(&self, offset: usize) -> u8 {
        (self.words[offset / 8] >> (8 * (offset % 8))) as u8
    }

    fn set_byte(&mut self, offset: usize, value: u8) {
        let shift = 8 * (offset % 8);
        let word = &mut self.words[offset / 8];
        *word = (*word & !(0xff << shift)) | ((value as u64) << shift);
    }

    fn number(&self, offset: usize, bytes: usize) -> u64 {
        let mut result = 0;
        for index in 0..bytes {
            result |= (self.byte(offset + index) as u64) << (8 * index);
        }
        result
    }

    fn set_number(&mut self, offset: usize, bytes: usize, value: u64) {
        for index in 0..bytes {
            self.set_byte(offset + index, (value >> (8 * index)) as u8);
        }
    }

    fn u32(&self, offset: usize) -> u32 {
        self.number(offset, 4) as u32
    }

    fn set_u32(&mut self, offset: usize, value: u32) {
        self.set_number(offset, 4, value as u64);
    }

    fn put(&mut self, offset: usize, bytes: &[u8]) {
        for (index, byte) in bytes.iter().enumerate() {
            self.set_byte(offset + index, *byte);
        }
    }

    fn text(&self, offset: usize, size: usize) -> String {
        let bytes: Vec<u8> = (0..size).map(|index| self.byte(offset + index)).collect();
        String::from_utf8_lossy(&bytes).into_owned()
    }

    fn clear(&mut self, offset: usize, size: usize) {
        for index in 0..size {
            self.set_byte(offset + index, 0);
        }
    }

    /// Puts a path where the host reads it, and gives where that is and its size.
    fn path(&mut self, text: &str) -> (u32, u32) {
        self.put(TEXT, text.as_bytes());
        (self.at(TEXT), text.len() as u32)
    }

    fn second_path(&mut self, text: &str) -> (u32, u32) {
        self.put(SECOND_TEXT, text.as_bytes());
        (self.at(SECOND_TEXT), text.len() as u32)
    }

    /// Sets up one buffer of `DATA` for a transfer, with these bytes in it.
    fn vector(&mut self, bytes: &[u8], size: usize) -> u32 {
        self.clear(DATA, 256);
        self.put(DATA, bytes);
        let start = self.at(DATA);
        self.set_u32(VECTOR, start);
        self.set_u32(VECTOR + 4, size as u32);
        self.at(VECTOR)
    }

    /// Sets up an address of the first version: 4 bytes of IPv4.
    fn narrow(&mut self, bytes: [u8; 4]) -> u32 {
        self.clear(STORAGE, 128);
        self.put(STORAGE, &bytes);
        let start = self.at(STORAGE);
        self.set_u32(ADDRESS, start);
        self.set_u32(ADDRESS + 4, 4);
        self.at(ADDRESS)
    }

    /// Sets up an address of the second version: the family, and then the bytes.
    fn wide(&mut self, family: u16, bytes: &[u8]) -> u32 {
        self.clear(STORAGE, 128);
        self.set_number(STORAGE, 2, family as u64);
        self.put(STORAGE + 2, bytes);
        let start = self.at(STORAGE);
        self.set_u32(ADDRESS, start);
        self.set_u32(ADDRESS + 4, 128);
        self.at(ADDRESS)
    }
}

const LOOPBACK: [u8; 4] = [127, 0, 0, 1];
const INET: u32 = 1;
const UNIX: u32 = 3;
const DATAGRAMS: u32 = 1;
const STREAM: u32 = 2;

/// Every right there is.
const RIGHTS: u64 = 0x1fff_ffff;
/// The rights to read a file or a directory.
const READING: u64 = 0x4002;
/// The directory that the host gives.
const SCRATCH: u32 = 3;

fn say(name: &str, error: u32, what: String) {
    if what.is_empty() {
        println!("{name}: {error}");
    } else {
        println!("{name}: {error}, {what}");
    }
}

fn open(memory: &mut Memory, name: &str, creation: u32, flags: u32) -> u32 {
    let (path, size) = memory.path(name);
    // A directory is opened with the rights to read it only.
    let rights = if creation & 2 != 0 { READING } else { RIGHTS };
    let error = host::path_open(SCRATCH, 1, path, size, creation, rights, rights, flags, memory.at(OUT));
    if error != 0 {
        println!("path_open of {name} failed: {error}");
    }
    memory.u32(OUT)
}

fn the_program(memory: &mut Memory) {
    let error = host::args_sizes_get(memory.at(OUT), memory.at(OUT + 4));
    let (count, size) = (memory.u32(OUT) as usize, memory.u32(OUT + 4) as usize);
    say("args_sizes_get", error, format!("{count} arguments"));
    let error = host::args_get(memory.at(DATA), memory.at(LARGE));
    let mut arguments = Vec::new();
    for index in 1..count {
        let start = memory.u32(DATA + 4 * index) as usize - memory.at(0) as usize;
        let length = (start..LARGE + size).take_while(|at| memory.byte(*at) != 0).count();
        arguments.push(memory.text(start, length));
    }
    say("args_get", error, arguments.join(" "));

    let error = host::environ_sizes_get(memory.at(OUT), memory.at(OUT + 4));
    let (count, size) = (memory.u32(OUT) as usize, memory.u32(OUT + 4) as usize);
    say("environ_sizes_get", error, format!("{}", count >= 2));
    let error = host::environ_get(memory.at(DATA), memory.at(LARGE));
    let all = memory.text(LARGE, size);
    say("environ_get", error, format!("{}", all.split('\0').any(|it| it == "HOST_TEST=yes")));

    let error = host::clock_res_get(1, memory.at(OUT));
    say("clock_res_get", error, format!("{}", memory.number(OUT, 8) > 0));
    let error = host::clock_time_get(1, 1, memory.at(OUT));
    let first = memory.number(OUT, 8);
    host::clock_time_get(1, 1, memory.at(OUT));
    say("clock_time_get", error, format!("{}", memory.number(OUT, 8) >= first && first > 0));

    memory.clear(DATA, 32);
    let error = host::random_get(memory.at(DATA), 32);
    say("random_get", error, format!("{}", (0..32).any(|index| memory.byte(DATA + index) != 0)));
    say("sched_yield", host::sched_yield(), String::new());
}

fn files(memory: &mut Memory) {
    let error = host::fd_prestat_get(SCRATCH, memory.at(OUT));
    let size = memory.u32(OUT + 4);
    say("fd_prestat_get", error, format!("kind {}, {size} bytes", memory.byte(OUT)));
    let error = host::fd_prestat_dir_name(SCRATCH, memory.at(DATA), size);
    say("fd_prestat_dir_name", error, memory.text(DATA, size as usize));

    let (path, size) = memory.path("folder");
    say("path_create_directory", host::path_create_directory(SCRATCH, path, size), String::new());
    let (path, size) = memory.path("folder/file");
    let error = host::path_open(SCRATCH, 1, path, size, 1, RIGHTS, RIGHTS, 0, memory.at(OUT));
    let file = memory.u32(OUT);
    say("path_open", error, format!("{}", file > SCRATCH));

    let vector = memory.vector(b"hello world", 11);
    let error = host::fd_write(file, vector, 1, memory.at(OUT));
    say("fd_write", error, format!("{} bytes", memory.u32(OUT)));
    let error = host::fd_tell(file, memory.at(OUT));
    say("fd_tell", error, format!("at {}", memory.number(OUT, 8)));
    let error = host::fd_seek(file, 0, 0, memory.at(OUT));
    say("fd_seek", error, format!("at {}", memory.number(OUT, 8)));
    let vector = memory.vector(b"", 5);
    let error = host::fd_read(file, vector, 1, memory.at(OUT));
    say("fd_read", error, memory.text(DATA, memory.u32(OUT) as usize));
    let vector = memory.vector(b"", 5);
    let error = host::fd_pread(file, vector, 1, 6, memory.at(OUT));
    say("fd_pread", error, memory.text(DATA, memory.u32(OUT) as usize));
    let vector = memory.vector(b"HELLO", 5);
    let error = host::fd_pwrite(file, vector, 1, 0, memory.at(OUT));
    say("fd_pwrite", error, format!("{} bytes", memory.u32(OUT)));
    say("fd_sync", host::fd_sync(file), String::new());
    say("fd_datasync", host::fd_datasync(file), String::new());

    let error = host::fd_filestat_get(file, memory.at(DATA));
    say("fd_filestat_get", error, format!("kind {}, {} bytes", memory.byte(DATA + 16), memory.number(DATA + 32, 8)));
    let error = host::fd_filestat_set_size(file, 20);
    host::fd_filestat_get(file, memory.at(DATA));
    say("fd_filestat_set_size", error, format!("{} bytes", memory.number(DATA + 32, 8)));
    let error = host::fd_filestat_set_times(file, 1_000_000_000, 2_000_000_000, 1 | 4);
    host::fd_filestat_get(file, memory.at(DATA));
    say("fd_filestat_set_times", error, format!("read at {}, written at {}", memory.number(DATA + 40, 8), memory.number(DATA + 48, 8)));
    let error = host::fd_allocate(file, 0, 64);
    host::fd_filestat_get(file, memory.at(DATA));
    say("fd_allocate", error, format!("{} bytes", memory.number(DATA + 32, 8)));
    say("fd_advise", host::fd_advise(file, 0, 64, 1), String::new());

    let error = host::fd_fdstat_get(file, memory.at(DATA));
    say("fd_fdstat_get", error, format!("kind {}, flags {}", memory.byte(DATA), memory.number(DATA + 2, 2)));
    let error = host::fd_fdstat_set_flags(file, 1);
    host::fd_fdstat_get(file, memory.at(DATA));
    say("fd_fdstat_set_flags", error, format!("flags {}", memory.number(DATA + 2, 2)));
    // Only the rights to read and to seek are left.
    let error = host::fd_fdstat_set_rights(file, 2 | 4, 0);
    host::fd_fdstat_get(file, memory.at(DATA));
    say("fd_fdstat_set_rights", error, format!("rights {}", memory.number(DATA + 8, 8)));
    let vector = memory.vector(b"more", 4);
    say("fd_write without the right", host::fd_write(file, vector, 1, memory.at(OUT)), String::new());

    // The first file takes the place of a second one, which is closed by that.
    let other = open(memory, "folder/other", 1, 0);
    let error = host::fd_renumber(file, other);
    let vector = memory.vector(b"", 5);
    host::fd_seek(other, 0, 0, memory.at(OUT));
    host::fd_read(other, vector, 1, memory.at(OUT));
    say("fd_renumber", error, memory.text(DATA, memory.u32(OUT) as usize));
    let vector = memory.vector(b"", 5);
    say("fd_read of the old number", host::fd_read(file, vector, 1, memory.at(OUT)), String::new());
    say("fd_close", host::fd_close(other), String::new());
}

fn paths(memory: &mut Memory) {
    let (path, size) = memory.path("folder/file");
    let error = host::path_filestat_get(SCRATCH, 1, path, size, memory.at(DATA));
    say("path_filestat_get", error, format!("kind {}, {} bytes", memory.byte(DATA + 16), memory.number(DATA + 32, 8)));
    let error = host::path_filestat_set_times(SCRATCH, 1, path, size, 3_000_000_000, 4_000_000_000, 1 | 4);
    host::path_filestat_get(SCRATCH, 1, path, size, memory.at(DATA));
    say("path_filestat_set_times", error, format!("read at {}, written at {}", memory.number(DATA + 40, 8), memory.number(DATA + 48, 8)));

    let (new_path, new_size) = memory.second_path("folder/link");
    let error = host::path_link(SCRATCH, 0, path, size, SCRATCH, new_path, new_size);
    host::path_filestat_get(SCRATCH, 1, path, size, memory.at(DATA));
    say("path_link", error, format!("{} links", memory.number(DATA + 24, 8)));
    let (path, size) = memory.path("folder/link");
    let (new_path, new_size) = memory.second_path("folder/moved");
    say("path_rename", host::path_rename(SCRATCH, path, size, SCRATCH, new_path, new_size), String::new());
    let (target, target_size) = memory.path("file");
    let (new_path, new_size) = memory.second_path("folder/symbolic");
    say("path_symlink", host::path_symlink(target, target_size, SCRATCH, new_path, new_size), String::new());
    let error = host::path_readlink(SCRATCH, new_path, new_size, memory.at(DATA), 64, memory.at(OUT));
    say("path_readlink", error, memory.text(DATA, memory.u32(OUT) as usize));

    let folder = open(memory, "folder", 2, 0);
    let error = host::fd_readdir(folder, memory.at(LARGE), 4096, 0, memory.at(OUT));
    let (used, mut at, mut names) = (memory.u32(OUT) as usize, 0, Vec::new());
    while at + 24 <= used {
        let length = memory.u32(LARGE + at + 16) as usize;
        let name = memory.text(LARGE + at + 24, length);
        if name != "." && name != ".." {
            names.push(name);
        }
        at += 24 + length;
    }
    names.sort();
    say("fd_readdir", error, names.join(" "));
    host::fd_close(folder);

    for name in ["folder/file", "folder/moved", "folder/other", "folder/symbolic"] {
        let (path, size) = memory.path(name);
        say("path_unlink_file", host::path_unlink_file(SCRATCH, path, size), String::new());
    }
    let (path, size) = memory.path("folder");
    say("path_remove_directory", host::path_remove_directory(SCRATCH, path, size), String::new());
    say("path_filestat_get of what is gone", host::path_filestat_get(SCRATCH, 1, path, size, memory.at(DATA)), String::new());
}

/// Asks for a clock's event after a millisecond, with one of the two functions.
fn waits(memory: &mut Memory) {
    for is_edge in [false, true] {
        memory.clear(LARGE, 256);
        memory.set_number(LARGE, 8, 77);
        memory.set_u32(LARGE + 16, 1);
        memory.set_number(LARGE + 24, 8, 1_000_000);
        let (wanted, events, count) = (memory.at(LARGE), memory.at(LARGE + 128), memory.at(OUT));
        let error = if is_edge {
            host::epoll_oneoff(wanted, events, 1, count)
        } else {
            host::poll_oneoff(wanted, events, 1, count)
        };
        let what = format!(
            "{} event, of number {} and kind {}",
            memory.u32(OUT),
            memory.number(LARGE + 128, 8),
            memory.byte(LARGE + 138)
        );
        say(if is_edge { "epoll_oneoff" } else { "poll_oneoff" }, error, what);
    }
}

fn first_sockets(memory: &mut Memory) {
    let error = host::sock_open(INET, STREAM, memory.at(OUT));
    let listener = memory.u32(OUT);
    say("sock_open", error, String::new());
    memory.set_u32(DATA, 1);
    say("sock_setsockopt", host::sock_setsockopt(listener, 0, 0, memory.at(DATA), 4), String::new());
    memory.set_u32(DATA, 0);
    memory.set_u32(OUT, 4);
    let error = host::sock_getsockopt(listener, 0, 0, memory.at(DATA), memory.at(OUT));
    say("sock_getsockopt", error, format!("reuses its address: {}", memory.u32(DATA) != 0));
    let address = memory.narrow(LOOPBACK);
    say("sock_bind", host::sock_bind(listener, address, 0), String::new());
    say("sock_listen", host::sock_listen(listener, 4), String::new());
    memory.narrow([0; 4]);
    let error = host::sock_getlocaladdr(listener, address, memory.at(OUT), memory.at(OUT + 4));
    let port = memory.u32(OUT + 4);
    say("sock_getlocaladdr", error, format!("kind {}, {}, a port: {}", memory.u32(OUT), memory.text(STORAGE, 4).escape_debug(), port > 0));

    host::sock_open(INET, STREAM, memory.at(OUT));
    let client = memory.u32(OUT);
    let address = memory.narrow(LOOPBACK);
    say("sock_connect", host::sock_connect(client, address, port), String::new());
    let error = host::sock_accept(listener, memory.at(OUT));
    let accepted = memory.u32(OUT);
    say("sock_accept", error, String::new());
    memory.narrow([0; 4]);
    let error = host::sock_getpeeraddr(client, address, memory.at(OUT), memory.at(OUT + 4));
    say("sock_getpeeraddr", error, format!("the listener's port: {}", memory.u32(OUT + 4) == port));

    let vector = memory.vector(b"ping", 4);
    let error = host::sock_send(client, vector, 1, 0, memory.at(OUT));
    say("sock_send", error, format!("{} bytes", memory.u32(OUT)));
    let vector = memory.vector(b"", 16);
    let error = host::sock_recv(accepted, vector, 1, 0, memory.at(OUT), memory.at(OUT + 4));
    say("sock_recv", error, memory.text(DATA, memory.u32(OUT) as usize));
    say("sock_shutdown", host::sock_shutdown(client, 3), String::new());
    let vector = memory.vector(b"", 16);
    let error = host::sock_recv(accepted, vector, 1, 0, memory.at(OUT), memory.at(OUT + 4));
    say("sock_recv after that", error, format!("{} bytes", memory.u32(OUT)));
    for file in [client, accepted, listener] {
        host::fd_close(file);
    }

    // Datagrams, between two sockets.
    host::sock_open(INET, DATAGRAMS, memory.at(OUT));
    let (to, address) = (memory.u32(OUT), memory.narrow(LOOPBACK));
    host::sock_bind(to, address, 0);
    host::sock_getlocaladdr(to, address, memory.at(OUT), memory.at(OUT + 4));
    let port = memory.u32(OUT + 4);
    host::sock_open(INET, DATAGRAMS, memory.at(OUT));
    let from = memory.u32(OUT);
    let (vector, address) = (memory.vector(b"datagram", 8), memory.narrow(LOOPBACK));
    let error = host::sock_send_to(from, vector, 1, address, port, 0, memory.at(OUT));
    say("sock_send_to", error, format!("{} bytes", memory.u32(OUT)));
    let (vector, address) = (memory.vector(b"", 16), memory.narrow([0; 4]));
    let error = host::sock_recv_from(to, vector, 1, address, 0, memory.at(OUT), memory.at(OUT + 4));
    say("sock_recv_from", error, format!("{} from {}", memory.text(DATA, memory.u32(OUT) as usize), memory.text(STORAGE, 4).escape_debug()));
    host::fd_close(from);
    host::fd_close(to);
}

/// The same with the second version, over a family: IPv4, or `AF_UNIX` with a path on the host.
fn second_sockets(memory: &mut Memory, family: u32, place: &[u8], label: &str) {
    let error = host::sock_open_v2(family, STREAM, memory.at(OUT));
    let listener = memory.u32(OUT);
    say(&format!("sock_open_v2 {label}"), error, String::new());
    let address = memory.wide(family as u16, place);
    say("sock_bind_v2", host::sock_bind_v2(listener, address, 0), String::new());
    say("sock_listen_v2", host::sock_listen_v2(listener, 4), String::new());
    memory.wide(0, &[]);
    let error = host::sock_getlocaladdr_v2(listener, address, memory.at(OUT));
    let port = memory.u32(OUT);
    let what = if family == UNIX {
        // A path has no port, and the host leaves that number as it likes.
        let path = memory.text(STORAGE + 2, place.len());
        format!("family {}, its path: {}", memory.number(STORAGE, 2), path.as_bytes() == place)
    } else {
        format!("family {}, a port: {}", memory.number(STORAGE, 2), port > 0)
    };
    say("sock_getlocaladdr_v2", error, what);

    host::sock_open_v2(family, STREAM, memory.at(OUT));
    let client = memory.u32(OUT);
    let address = memory.wide(family as u16, place);
    say("sock_connect_v2", host::sock_connect_v2(client, address, port), String::new());
    let error = host::sock_accept_v2(listener, 4, memory.at(OUT));
    let accepted = memory.u32(OUT);
    host::fd_fdstat_get(accepted, memory.at(DATA));
    say("sock_accept_v2", error, format!("flags {}", memory.number(DATA + 2, 2)));
    host::fd_fdstat_set_flags(accepted, 0);
    memory.wide(0, &[]);
    let error = host::sock_getpeeraddr_v2(client, address, memory.at(OUT));
    let same = family == UNIX || memory.u32(OUT) == port;
    say("sock_getpeeraddr_v2", error, format!("family {}, the listener's port: {same}", memory.number(STORAGE, 2)));

    let vector = memory.vector(b"second", 6);
    let error = host::sock_send_v2(client, vector, 1, 0, memory.at(OUT));
    say("sock_send_v2", error, format!("{} bytes", memory.u32(OUT)));
    let vector = memory.vector(b"", 16);
    let error = host::sock_recv_v2(accepted, vector, 1, 0, memory.at(OUT), memory.at(OUT + 4));
    say("sock_recv_v2", error, memory.text(DATA, memory.u32(OUT) as usize));
    if family == INET {
        full_stream(memory, client);
    }
    for file in [client, accepted, listener] {
        host::fd_close(file);
    }
}

fn second_datagrams(memory: &mut Memory) {
    host::sock_open_v2(INET, DATAGRAMS, memory.at(OUT));
    let (to, address) = (memory.u32(OUT), memory.wide(INET as u16, &LOOPBACK));
    host::sock_bind_v2(to, address, 0);
    host::sock_getlocaladdr_v2(to, address, memory.at(OUT));
    let port = memory.u32(OUT);
    host::sock_open_v2(INET, DATAGRAMS, memory.at(OUT));
    let from = memory.u32(OUT);
    let address = memory.wide(INET as u16, &LOOPBACK);
    host::sock_bind_v2(from, address, 0);
    host::sock_getlocaladdr_v2(from, address, memory.at(OUT));
    let senders_port = memory.u32(OUT);

    let (vector, address) = (memory.vector(b"datagram", 8), memory.wide(INET as u16, &LOOPBACK));
    let error = host::sock_send_to_v2(from, vector, 1, address, port, 0, memory.at(OUT));
    say("sock_send_to_v2", error, format!("{} bytes", memory.u32(OUT)));
    let (vector, address) = (memory.vector(b"", 16), memory.wide(0, &[]));
    memory.clear(OUT, 16);
    let error = host::sock_recv_from_v2(to, vector, 1, address, 0, memory.at(OUT + 8), memory.at(OUT), memory.at(OUT + 4));
    // The host leaves the port in the network's order.
    let came = memory.number(OUT + 8, 2) as u16;
    let what = format!(
        "{} from family {}, {}, the sender's port: {}",
        memory.text(DATA, memory.u32(OUT) as usize),
        memory.number(STORAGE, 2),
        memory.text(STORAGE + 2, 4).escape_debug(),
        came.swap_bytes() as u32 == senders_port
    );
    say("sock_recv_from_v2", error, what);
    messages(memory, from, to, port);
    host::fd_close(from);
    host::fd_close(to);
}

// Exercise the Linux wrappers as well as the raw imports above. A Linux header and
// each of its buffers have 64-bit words even though the host takes 32-bit addresses.
const DONTWAIT: usize = 0x40;

fn message(memory: &mut Memory, count: usize, size: usize) -> usize {
    memory.clear(TEXT, 56);
    let vectors = memory.at(LARGE);
    memory.set_number(TEXT + 16, 8, vectors as u64);
    memory.set_number(TEXT + 24, 8, count as u64);
    for index in 0..count {
        let start = memory.at(DATA + index * size);
        memory.set_number(LARGE + index * 16, 8, start as u64);
        memory.set_number(LARGE + index * 16 + 8, 8, size as u64);
    }
    memory.at(TEXT) as usize
}

fn flags(memory: &Memory, file: u32) -> u64 {
    assert_eq!(host::fd_fdstat_get(file, memory.at(OUT)), 0);
    memory.number(OUT + 2, 2)
}

fn full_stream(memory: &mut Memory, client: u32) {
    // The peer never reads. A lost MSG_DONTWAIT would hang here until host.sh's timeout.
    memory.set_u32(DATA, 4096);
    assert_eq!(host::sock_setsockopt(client, 0, 5, memory.at(DATA), 4), 0);
    let header = message(memory, 1, 2048);
    let mut sent = 0;
    for _ in 0..4096 {
        sent = calls::sendmsg(client as usize, header, DONTWAIT);
        if sent <= 0 {
            break;
        }
    }
    assert_eq!(sent, -11);
    assert_eq!(flags(memory, client), 0);
    println!("full stream returned EAGAIN and stayed blocking");
}

fn messages(memory: &mut Memory, from: u32, to: u32, port: u32) {
    let (sender, receiver) = (from as usize, to as usize);
    memory.clear(STORAGE, 16);
    memory.set_number(STORAGE, 2, 2);
    memory.set_number(STORAGE + 2, 2, (port as u16).swap_bytes() as u64);
    memory.put(STORAGE + 4, &LOOPBACK);
    let address = memory.at(STORAGE) as usize;
    for count in [65, 1024] {
        let header = message(memory, count, 1);
        memory.set_number(TEXT, 8, address as u64);
        memory.set_number(TEXT + 8, 8, 16);
        memory.set_byte(DATA + count - 1, 42);
        assert_eq!(calls::sendmsg(sender, header, DONTWAIT), count as isize);
        assert_eq!(flags(memory, from), 0);
        memory.clear(TEXT, 16);
        memory.set_byte(DATA + count - 1, 0);
        assert_eq!(calls::recvmsg(receiver, header, DONTWAIT), count as isize);
        assert_eq!(memory.byte(DATA + count - 1), 42);
        assert_eq!(flags(memory, to), 0);
        assert_eq!(calls::recvmsg(receiver, header, DONTWAIT), -11);
        assert_eq!(flags(memory, to), 0);
    }
    let header = memory.at(TEXT) as usize;
    memory.set_number(TEXT + 24, 8, 1025);
    assert_eq!(calls::sendmsg(sender, header, 0), -90);
    assert_eq!(calls::recvmsg(receiver, header, 0), -90);
    println!("one datagram for 65 and 1024 buffers, 1025 refused");

    // A failed mode change must leave a queued message untouched.
    let data = memory.at(DATA) as usize;
    assert_eq!(calls::sendto(sender, data, 1, DONTWAIT, address, 16), 1);
    assert_eq!(flags(memory, from), 0);
    assert_eq!(flags(memory, to), 0);
    let rights = memory.number(OUT + 8, 8) & !8;
    assert_eq!(host::fd_fdstat_set_rights(to, rights, 0), 0);
    let header = message(memory, 1, 1);
    assert_eq!(calls::recvmsg(receiver, header, DONTWAIT), -1);
    assert_eq!(calls::sendto(receiver, data, 1, DONTWAIT, address, 16), -1);
    assert_eq!(calls::recvmsg(receiver, header, 0), 1);
    assert_eq!(host::fd_fdstat_set_flags(from, 4), 0);
    assert_eq!(calls::recvmsg(sender, header, DONTWAIT), -11);
    assert_eq!(flags(memory, from), 4);
    println!("nonblocking calls respect descriptor rights and flags");

    // A writable descriptor keeps even a broken timeout conversion from hanging.
    memory.set_u32(VECTOR, from);
    memory.set_u32(VECTOR + 4, 4);
    for (seconds, nanos) in [(!0u64, 0), (0, !0u64), (0, 1_000_000_000)] {
        memory.set_number(DATA, 8, seconds);
        memory.set_number(DATA + 8, 8, nanos);
        assert_eq!(calls::ppoll(memory.at(VECTOR) as usize, 1, data), -22);
    }
    println!("ppoll refused invalid times");
}

/// One result has room for an address and a name, which the host fills in.
fn names(memory: &mut Memory) {
    memory.clear(LARGE, 1024);
    let (result, address, bytes, name) = (LARGE + 64, LARGE + 128, LARGE + 192, LARGE + 256);
    let (address_at, bytes_at, name_at, result_at) = (memory.at(address), memory.at(bytes), memory.at(name), memory.at(result));
    memory.set_u32(result + 12, address_at);
    memory.set_u32(result + 16, name_at);
    memory.set_u32(result + 20, 64);
    memory.set_u32(address + 4, 26);
    memory.set_u32(address + 8, bytes_at);
    memory.set_u32(LARGE + 32, result_at);
    // The hints: a number for the host and for the service, for IPv4 and a stream.
    memory.set_number(LARGE, 2, 4 | 8);
    memory.set_byte(LARGE + 2, INET as u8);
    memory.set_byte(LARGE + 3, STREAM as u8);
    let (node, node_size) = memory.path("127.0.0.1");
    let (service, service_size) = memory.second_path("8080");
    let error = host::sock_getaddrinfo(node, node_size, service, service_size, memory.at(LARGE), memory.at(LARGE + 32), 1, memory.at(OUT));
    let port = ((memory.byte(bytes) as u32) << 8) | memory.byte(bytes + 1) as u32;
    let what = format!(
        "{} result, of family {}, port {}, {}",
        memory.u32(OUT),
        memory.byte(result + 2),
        port,
        memory.text(bytes + 2, 4).escape_debug()
    );
    say("sock_getaddrinfo", error, what);
}

fn main() {
    let mut memory = Memory::new();
    the_program(&mut memory);
    files(&mut memory);
    paths(&mut memory);
    waits(&mut memory);
    first_sockets(&mut memory);
    second_sockets(&mut memory, INET, &LOOPBACK, "for IPv4");
    second_datagrams(&mut memory);
    match std::env::var("HOST_SCRATCH") {
        Ok(folder) => second_sockets(&mut memory, UNIX, format!("{folder}/socket").as_bytes(), "for a path"),
        Err(_) => println!("HOST_SCRATCH isn't set"),
    }
    names(&mut memory);

    // A signal that the host doesn't know, and then none at all, which is only a check.
    say("proc_raise", host::proc_raise(99), String::new());
    say("proc_raise of no signal", host::proc_raise(0), String::new());
    println!("proc_exit: 42 is the status");
    std::io::stdout().flush().unwrap();
    host::proc_exit(42);
    println!("it returned");
}
