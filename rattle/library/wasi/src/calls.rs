// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! The start of a program, and Linux's system calls about the process and the clocks.

use crate::memory::{EVENT, NAME, RESULT, SIZES, SUBSCRIPTION, VECTOR, fill, get, get32, put, put8, put32};
use crate::pages::{map_pages, unmap_pages};
use crate::raw;

pub const ENOSYS: i64 = 38;
pub const EINVAL: i64 = 22;

/// Linux's number for each of WASI's errors, in WASI's order.
const ERRORS: [u8; 77] = [
    0, 7, 13, 98, 99, 97, 11, 114, 9, 74, 16, 125, 10, 103, 111, 104, 35, 89, 33, 122, 17, 14, 27, 113, 43, 84,
    115, 4, 22, 5, 106, 21, 40, 24, 31, 90, 72, 36, 100, 102, 101, 23, 105, 19, 2, 8, 37, 67, 12, 42, 92, 28, 38,
    107, 20, 39, 131, 88, 95, 25, 6, 75, 130, 1, 32, 71, 93, 91, 34, 30, 29, 3, 116, 110, 26, 18, 13,
];

/// What Linux returns for an error of WASI's: its own number, negated.
pub fn failed(error: isize) -> i64 {
    let index = error as usize;
    if index < 77 { -(ERRORS[index] as i64) } else { -EINVAL }
}

/// Records the arguments and the environment where `core::operations::inputs` points: where the
/// arguments' strings start, where the environment's start and where those end, and then the same
/// for the lists of pointers to them, each of which ends with a null.
pub fn start() {
    unsafe {
        fill(SIZES, 16);
        raw::args_sizes_get(SIZES as usize, (SIZES + 4) as usize);
        raw::environ_sizes_get((SIZES + 8) as usize, (SIZES + 12) as usize);
        let (arguments, argument_bytes) = (get32(SIZES), get32(SIZES + 4));
        let (variables, variable_bytes) = (get32(SIZES + 8), get32(SIZES + 12));
        let strings = map_pages(argument_bytes + variable_bytes + 1);
        let narrow_size = (arguments + variables + 1) * 4;
        let narrow = map_pages(narrow_size);
        let lists = map_pages((arguments + variables + 2) * 8);
        if strings == 0 || narrow == 0 || lists == 0 {
            raw::proc_exit(133);
        }
        raw::args_get(narrow as usize, strings as usize);
        raw::environ_get((narrow + arguments * 4) as usize, (strings + argument_bytes) as usize);
        let mut index = 0;
        while index < arguments {
            put(lists + index * 8, get32(narrow + index * 4));
            index += 1;
        }
        let variable_list = lists + (arguments + 1) * 8;
        index = 0;
        while index < variables {
            put(variable_list + index * 8, get32(narrow + (arguments + index) * 4));
            index += 1;
        }
        unmap_pages(narrow, narrow_size);
        let bounds = raw::addr(raw::inputs().as_ptr()) as u64;
        put(bounds, strings);
        put(bounds + 8, strings + argument_bytes);
        put(bounds + 16, strings + argument_bytes + variable_bytes);
        put(bounds + 24, lists);
        put(bounds + 32, variable_list);
        put(bounds + 40, variable_list + (variables + 1) * 8);
    }
}

fn write_all(file: u64, bytes: u64, size: u64) {
    unsafe {
        let (mut start, mut left) = (bytes, size);
        while left > 0 {
            put32(VECTOR, start);
            put32(VECTOR + 4, left);
            if raw::fd_write(file as usize, VECTOR as usize, 1, RESULT as usize) != 0 {
                return;
            }
            let written = get32(RESULT);
            if written == 0 || written > left {
                return;
            }
            start += written;
            left -= written;
        }
    }
}

/// Writes a panic's message to the standard error.
pub fn report(text: u64, size: u64) -> i64 {
    write_all(crate::files::led(2), text, size);
    size as i64
}

pub fn linux_exit_group(status: u64) -> i64 {
    unsafe {
        raw::proc_exit((status & 255) as usize);
    }
    0
}

pub fn linux_getpid() -> i64 {
    1
}

pub fn linux_gettid() -> i64 {
    1
}

pub fn linux_sched_yield() -> i64 {
    unsafe { failed(raw::sched_yield()) }
}

pub fn linux_getrandom(buffer: u64, size: u64, flags: u64) -> i64 {
    let _ = flags;
    let error = unsafe { raw::random_get(buffer as usize, size as usize) };
    if error != 0 { failed(error) } else { size as i64 }
}

const BILLION: u64 = 1_000_000_000;

/// WASI's clock for one of Linux's: the real time, or else the monotonic one.
fn clock_of(clock: u64) -> u64 {
    match clock {
        0 | 5 | 8 | 11 => 0,
        2 => 2,
        3 => 3,
        _ => 1,
    }
}

fn now(clock: u64) -> Result<u64, i64> {
    let error = unsafe { raw::clock_time_get(clock_of(clock) as usize, 1, RESULT as usize) };
    if error != 0 {
        // A host may lack the clocks of the processor's time.
        let again = unsafe { raw::clock_time_get(1, 1, RESULT as usize) };
        if again != 0 {
            return Err(failed(error));
        }
    }
    Ok(get(RESULT))
}

pub fn linux_clock_gettime(clock: u64, buffer: u64) -> i64 {
    match now(clock) {
        Ok(time) => {
            put(buffer, time / BILLION);
            put(buffer + 8, time % BILLION);
            0
        }
        Err(error) => error,
    }
}

pub fn linux_clock_getres(clock: u64, buffer: u64) -> i64 {
    let _ = clock;
    if buffer != 0 {
        put(buffer, 0);
        put(buffer + 8, 1);
    }
    0
}

pub fn linux_time(buffer: u64) -> i64 {
    match now(0) {
        Ok(time) => {
            let seconds = time / BILLION;
            if buffer != 0 {
                put(buffer, seconds);
            }
            seconds as i64
        }
        Err(error) => error,
    }
}

/// Waits for a clock, until a time or for one.
fn sleep(clock: u64, until: bool, asked: u64) -> i64 {
    let seconds = get(asked);
    let part = get(asked + 8);
    if part >= BILLION || seconds >= (1 << 63) {
        return -EINVAL;
    }
    let time = if seconds > (u64::MAX - part) / BILLION { u64::MAX } else { seconds * BILLION + part };
    fill(SUBSCRIPTION, 48);
    fill(EVENT, 32);
    put8(SUBSCRIPTION + 8, 0);
    put32(SUBSCRIPTION + 16, clock_of(clock));
    put(SUBSCRIPTION + 24, time);
    put(SUBSCRIPTION + 32, 1);
    put8(SUBSCRIPTION + 40, until as u64);
    let error = unsafe { raw::poll_oneoff(SUBSCRIPTION as usize, EVENT as usize, 1, RESULT as usize) };
    failed(error)
}

pub fn linux_nanosleep(asked: u64, left: u64) -> i64 {
    let _ = left;
    sleep(1, false, asked)
}

pub fn linux_clock_nanosleep(clock: u64, flags: u64, asked: u64, left: u64) -> i64 {
    let _ = left;
    sleep(clock, flags & 1 != 0, asked)
}

/// WASI has no users, so there is one, who is 0.
pub fn linux_getuid() -> i64 {
    0
}

pub fn linux_geteuid() -> i64 {
    0
}

pub fn linux_getgid() -> i64 {
    0
}

pub fn linux_getegid() -> i64 {
    0
}

/// One processor runs the program: the set has only the first, and it is 8 bytes.
pub fn linux_sched_getaffinity(process: u64, size: u64, set: u64) -> i64 {
    let _ = process;
    if size < 8 {
        return -EINVAL;
    }
    put(set, 1);
    8
}

pub fn linux_getppid() -> i64 {
    0
}

/// The mask stays 0o022, since no file here has a mode.
pub fn linux_umask(mask: u64) -> i64 {
    let _ = mask;
    0o022
}

pub fn linux_gettimeofday(buffer: u64, zone: u64) -> i64 {
    if zone != 0 {
        fill(zone, 8);
    }
    if buffer == 0 {
        return 0;
    }
    match now(0) {
        Ok(time) => {
            put(buffer, time / BILLION);
            put(buffer + 8, (time % BILLION) / 1000);
            0
        }
        Err(error) => error,
    }
}

/// Six names of 65 bytes each: the system's, the host's, the release, the version, the machine's
/// and the domain's.
pub fn linux_uname(buffer: u64) -> i64 {
    fill(buffer, 390);
    let names: [&[u8]; 5] = [b"WASI", b"localhost", b"preview1", b"0", b"wasm32"];
    let mut name = 0;
    while name < 5 {
        let text = names[name];
        let mut index = 0;
        while index < text.len() {
            put8(buffer + (name as u64) * 65 + index as u64, text[index] as u64);
            index += 1;
        }
        name += 1;
    }
    0
}

/// What a wait on a word is here. No other thread can change the word, so a wait that Linux would
/// start lasts for its time if it has one, and otherwise would never end: the program stops.
pub fn wait(word: u64, expected: u64, nanoseconds: u64, is_timed: u64) -> i64 {
    if get32(word) != expected & 0xffff_ffff {
        return 0;
    }
    if is_timed == 0 {
        let text = b"a thread waits for another, and this target runs one at a time\n";
        let mut index = 0;
        while index < text.len() {
            put8(NAME + index as u64, text[index] as u64);
            index += 1;
        }
        write_all(2, NAME, text.len() as u64);
        unsafe {
            raw::proc_exit(133);
        }
        return 0;
    }
    fill(SUBSCRIPTION, 48);
    fill(EVENT, 32);
    put8(SUBSCRIPTION + 8, 0);
    put32(SUBSCRIPTION + 16, 1);
    put(SUBSCRIPTION + 24, nanoseconds);
    put(SUBSCRIPTION + 32, 1);
    unsafe {
        raw::poll_oneoff(SUBSCRIPTION as usize, EVENT as usize, 1, RESULT as usize);
    }
    0
}
