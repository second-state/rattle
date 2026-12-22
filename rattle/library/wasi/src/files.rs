// Copyright 2026 Anthropic PBC
// SPDX-License-Identifier: Apache-2.0

//! Linux's system calls on files. WASI opens a path only below a folder that the host preopened, so
//! a path is first matched with those folders' names.

use crate::calls::{EINVAL, ENOSYS, failed};
use crate::memory::{FILESTAT, NAME, NAME_SIZE, PRESTAT, RESULT, VECTOR, copy, fill, get, get8, get32, put, put8, put32};
use crate::pages::{map_pages, unmap_pages};
use crate::raw;

const ENOENT: i64 = 2;
const ENOTTY: i64 = 25;
const ERANGE: i64 = 34;
const AT_FDCWD: u64 = 0xffff_ff9c;
const AT_SYMLINK_NOFOLLOW: u64 = 0x100;
const AT_REMOVEDIR: u64 = 0x200;
const MOST: u64 = 0x7fff_f000;

/// What Linux returns when a read or a write fails. A file that wasn't opened for it is a bad
/// descriptor there, and one without the right here.
fn refused(error: isize) -> i64 {
    if error == 2 || error == 76 { -EBADF } else { failed(error) }
}

const EBADF: i64 = 9;

/// Where each of the three standard files leads after `dup2`: nothing, or one more than the file
/// that it is a copy of.
const STANDARD: u64 = 928;

/// The file that reads and writes of this one go to.
pub fn led(file: u64) -> u64 {
    if file < 3 {
        let to = get8(STANDARD + file);
        if to != 0 {
            return to - 1;
        }
    }
    file
}

/// WASI can't copy a descriptor. One of the three standard files can lead to another of them,
/// which is what a program does to send its errors where its output goes.
pub fn linux_dup2(from: u64, to: u64) -> i64 {
    if from >= 3 || to >= 3 {
        return -ENOSYS;
    }
    let from = led(from);
    put8(STANDARD + to, if from == to { 0 } else { from + 1 });
    to as i64
}

pub fn linux_dup3(from: u64, to: u64, flags: u64) -> i64 {
    let _ = flags;
    if from == to { -EINVAL } else { linux_dup2(from, to) }
}

fn transfer(file: u64, bytes: u64, size: u64, offset: Option<u64>, writes: bool) -> i64 {
    let file = led(file);
    let size = if size > MOST { MOST } else { size };
    put32(VECTOR, bytes);
    put32(VECTOR + 4, size);
    let (file, vector, result) = (file as usize, VECTOR as usize, RESULT as usize);
    let error = unsafe {
        match (offset, writes) {
            (None, true) => raw::fd_write(file, vector, 1, result),
            (None, false) => raw::fd_read(file, vector, 1, result),
            (Some(offset), true) => raw::fd_pwrite(file, vector, 1, offset as usize, result),
            (Some(offset), false) => raw::fd_pread(file, vector, 1, offset as usize, result),
        }
    };
    if error != 0 { refused(error) } else { get32(RESULT) as i64 }
}

pub fn linux_write(file: u64, bytes: u64, size: u64) -> i64 {
    transfer(file, bytes, size, None, true)
}

pub fn linux_read(file: u64, buffer: u64, size: u64) -> i64 {
    transfer(file, buffer, size, None, false)
}

pub fn linux_pwrite64(file: u64, bytes: u64, size: u64, offset: u64) -> i64 {
    transfer(file, bytes, size, Some(offset), true)
}

pub fn linux_pread64(file: u64, buffer: u64, size: u64, offset: u64) -> i64 {
    transfer(file, buffer, size, Some(offset), false)
}

pub fn linux_close(file: u64) -> i64 {
    forget_place(file);
    unsafe { failed(raw::fd_close(file as usize)) }
}

pub fn linux_fsync(file: u64) -> i64 {
    unsafe { failed(raw::fd_sync(file as usize)) }
}

pub fn linux_fdatasync(file: u64) -> i64 {
    unsafe { failed(raw::fd_datasync(file as usize)) }
}

pub fn linux_ftruncate(file: u64, size: u64) -> i64 {
    unsafe { failed(raw::fd_filestat_set_size(file as usize, size as usize)) }
}

pub fn linux_lseek(file: u64, offset: u64, whence: u64) -> i64 {
    if whence > 2 {
        return -EINVAL;
    }
    let error = unsafe { raw::fd_seek(file as usize, offset as usize, whence as usize, RESULT as usize) };
    if error != 0 { failed(error) } else { get(RESULT) as i64 }
}

/// Whether a file is a terminal, which is all that the library asks of its settings.
pub fn linux_ioctl_tcgets(file: u64, buffer: u64) -> i64 {
    let _ = buffer;
    let error = unsafe { raw::fd_fdstat_get(file as usize, FILESTAT as usize) };
    if error != 0 {
        return failed(error);
    }
    if get8(FILESTAT) == 2 { 0 } else { -ENOTTY }
}

/// Where the current folder's path is kept, once `chdir` has set one: the address of three pages,
/// and the path's size. The path is in the first, and the other two are for paths made from it.
const CWD: u64 = 904;
const CWD_SIZE: u64 = 912;
const CWD_TURN: u64 = 920;
const PATH_ROOM: u64 = 4096;
const ENAMETOOLONG: i64 = 36;
const ENOTDIR: i64 = 20;

pub fn linux_getcwd(buffer: u64, size: u64) -> i64 {
    let (path, path_size) = (get(CWD), get(CWD_SIZE));
    if path == 0 {
        if size < 2 {
            return -ERANGE;
        }
        put8(buffer, 47);
        put8(buffer + 1, 0);
        return 2;
    }
    if size < path_size + 1 {
        return -ERANGE;
    }
    copy(buffer, path, path_size);
    put8(buffer + path_size, 0);
    (path_size + 1) as i64
}

/// A path from the current folder, as one from the root, if `chdir` has set that folder. It is in
/// one of two pages by turns, so that a call can have two such paths.
fn from_current(path: u64, size: u64) -> Result<Option<(u64, u64)>, i64> {
    let (pages, current_size) = (get(CWD), get(CWD_SIZE));
    if pages == 0 {
        return Ok(None);
    }
    if current_size + 1 + size > PATH_ROOM {
        return Err(-ENAMETOOLONG);
    }
    let turn = get(CWD_TURN) & 1;
    put(CWD_TURN, turn ^ 1);
    let made = pages + PATH_ROOM * (1 + turn);
    copy(made, pages, current_size);
    put8(made + current_size, 47);
    copy(made + current_size + 1, path, size);
    Ok(Some((made, current_size + 1 + size)))
}

pub fn linux_chdir(path: u64, size: u64) -> i64 {
    let size = trimmed(path, size);
    let error = look(AT_FDCWD, path, size, true);
    if error != 0 {
        return error;
    }
    if get8(FILESTAT + 16) != 3 {
        return -ENOTDIR;
    }
    if size > PATH_ROOM {
        return -ENAMETOOLONG;
    }
    if get8(path) == 47 {
        if get(CWD) == 0 {
            let pages = map_pages(PATH_ROOM * 3);
            if pages == 0 {
                return -12;
            }
            put(CWD, pages);
        }
        // The path may be in one of the pages, so it moves there as overlapping bytes.
        copy(get(CWD), path, size);
        put(CWD_SIZE, size);
        return 0;
    }
    match from_current(path, size) {
        Ok(Some((made, made_size))) => {
            copy(get(CWD), made, made_size);
            put(CWD_SIZE, made_size);
            0
        }
        // No folder was set, so the path is in the first folder that the host passed.
        Ok(None) => {
            let pages = map_pages(PATH_ROOM * 3);
            if pages == 0 {
                return -12;
            }
            let error = unsafe { raw::fd_prestat_get(3, PRESTAT as usize) };
            let name_size = get32(PRESTAT + 4);
            if error != 0 || name_size + 2 + size > PATH_ROOM {
                unmap_pages(pages, PATH_ROOM * 3);
                return -ENOENT;
            }
            // The folder's name gets the slash that starts a path, if it lacks it.
            put8(pages, 47);
            unsafe {
                raw::fd_prestat_dir_name(3, (pages + 1) as usize, name_size as usize);
            }
            let start = if get8(pages + 1) == 47 { 1 } else { 0 };
            // A folder named `.` stands for the root.
            let mut end = if name_size == 1 && get8(pages + 1) == 46 { 0 } else { name_size + 1 };
            while end > start + 1 && (get8(pages + end - 1) == 0 || get8(pages + end - 1) == 47) {
                end -= 1;
            }
            put8(pages + end, 47);
            copy(pages + end + 1, path, size);
            // The path starts at the page's start.
            copy(pages, pages + start, end + 1 + size - start);
            put(CWD, pages);
            put(CWD_SIZE, end + 1 + size - start);
            0
        }
        Err(error) => error,
    }
}

// ---- Paths

/// A path's size without the null that may end it.
fn trimmed(path: u64, size: u64) -> u64 {
    let mut end = 0;
    while end < size && get8(path + end) != 0 {
        end += 1;
    }
    end
}

/// How many bytes of a path a preopened folder's name covers, if the path is in that folder.
fn covered(path: u64, size: u64, name_size: u64) -> Option<u64> {
    let mut name_size = name_size;
    // A name may end with a null or with a slash.
    while name_size > 0 && (get8(NAME + name_size - 1) == 0 || (name_size > 1 && get8(NAME + name_size - 1) == 47)) {
        name_size -= 1;
    }
    let is_absolute = size > 0 && get8(path) == 47;
    if name_size == 1 && get8(NAME) == 46 {
        // With nothing else to hold it, a path from the root is one from this folder.
        return if is_absolute { Some(1) } else { Some(0) };
    }
    if name_size == 1 && get8(NAME) == 47 {
        return if is_absolute { Some(1) } else { None };
    }
    if name_size == 0 {
        return if is_absolute { None } else { Some(0) };
    }
    // WasmEdge names a folder without the slash that its path starts with, so the two are compared
    // without the slashes that start them.
    let mut name_start = 0;
    while name_start < name_size && get8(NAME + name_start) == 47 {
        name_start += 1;
    }
    let mut path_start = 0;
    while path_start < size && get8(path + path_start) == 47 {
        path_start += 1;
    }
    let (name_left, path_left) = (name_size - name_start, size - path_start);
    if path_left < name_left {
        return None;
    }
    let mut index = 0;
    while index < name_left {
        if get8(path + path_start + index) != get8(NAME + name_start + index) {
            return None;
        }
        index += 1;
    }
    if path_left == name_left {
        return Some(size);
    }
    if get8(path + path_start + name_left) == 47 { Some(path_start + name_left + 1) } else { None }
}

/// The folder to open a path below, and the rest of the path, as an address and a size.
fn resolve(folder: u64, path: u64, size: u64) -> Result<(u64, u64, u64), i64> {
    let size = trimmed(path, size);
    if size == 0 {
        return Err(-ENOENT);
    }
    if folder != AT_FDCWD && get8(path) != 47 {
        return Ok((folder, path, size));
    }
    let (path, size) = if get8(path) != 47 {
        match from_current(path, size) {
            Ok(Some(made)) => made,
            Ok(None) => (path, size),
            Err(error) => return Err(error),
        }
    } else {
        (path, size)
    };
    let is_absolute = get8(path) == 47;
    let mut best: Option<(u64, u64)> = None;
    let mut first: Option<u64> = None;
    let mut file = 3;
    loop {
        let error = unsafe { raw::fd_prestat_get(file as usize, PRESTAT as usize) };
        if error != 0 {
            break;
        }
        if first.is_none() {
            first = Some(file);
        }
        let name_size = get32(PRESTAT + 4);
        if get8(PRESTAT) == 0 && name_size <= NAME_SIZE {
            let error = unsafe { raw::fd_prestat_dir_name(file as usize, NAME as usize, name_size as usize) };
            if error == 0
                && let Some(skipped) = covered(path, size, name_size)
            {
                let is_better = match best {
                    Some((_, other)) => skipped > other,
                    None => true,
                };
                if is_better {
                    best = Some((file, skipped));
                }
            }
        }
        file += 1;
    }
    let (file, mut skipped) = match (best, first) {
        (Some(found), _) => found,
        // A path from the current folder is taken from the first folder that there is.
        (None, Some(first)) if !is_absolute => (first, 0),
        _ => return Err(-ENOENT),
    };
    while skipped < size && get8(path + skipped) == 47 {
        skipped += 1;
    }
    if skipped == size {
        // The folder itself, as a path that WASI takes.
        put8(NAME, 46);
        return Ok((file, NAME, 1));
    }
    Ok((file, path + skipped, size - skipped))
}

const O_WRONLY: u64 = 0o1;
const O_RDWR: u64 = 0o2;
const O_CREAT: u64 = 0o100;
const O_EXCL: u64 = 0o200;
const O_TRUNC: u64 = 0o1000;
const O_APPEND: u64 = 0o2000;
const O_NONBLOCK: u64 = 0o4000;
const O_DSYNC: u64 = 0o10000;
const O_DIRECTORY: u64 = 0o200000;
const O_NOFOLLOW: u64 = 0o400000;
const O_SYNC: u64 = 0o4010000;

const ALL_RIGHTS: u64 = (1 << 29) - 1;
const READ_RIGHTS: u64 = (1 << 1) | (1 << 14);
const WRITE_RIGHTS: u64 = (1 << 0) | (1 << 6) | (1 << 8) | (1 << 22);

pub fn linux_openat(folder: u64, path: u64, flags: u64, mode: u64, size: u64) -> i64 {
    let _ = mode;
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    let mut open = 0;
    if flags & O_CREAT != 0 {
        open |= 1;
    }
    if flags & O_DIRECTORY != 0 {
        open |= 2;
    }
    if flags & O_EXCL != 0 {
        open |= 4;
    }
    if flags & O_TRUNC != 0 {
        open |= 8;
    }
    let mut file_flags = 0;
    if flags & O_APPEND != 0 {
        file_flags |= 1;
    }
    if flags & O_DSYNC != 0 {
        file_flags |= 2;
    }
    if flags & O_NONBLOCK != 0 {
        file_flags |= 4;
    }
    if flags & O_SYNC == O_SYNC {
        file_flags |= 16;
    }
    let mut rights = ALL_RIGHTS & !(READ_RIGHTS | WRITE_RIGHTS);
    let access = flags & 3;
    if access != O_WRONLY {
        rights |= READ_RIGHTS;
    }
    if access == O_WRONLY || access == O_RDWR {
        rights |= WRITE_RIGHTS;
    }
    if flags & O_DIRECTORY != 0 {
        // A folder isn't opened for the rights that only a file has.
        rights &= !((1 << 0) | (1 << 2) | (1 << 5) | (1 << 6) | (1 << 7) | (1 << 8) | (1 << 22) | (1 << 1));
    }
    let lookup = if flags & O_NOFOLLOW != 0 { 0 } else { 1 };
    let error = unsafe {
        raw::path_open(
            folder as usize,
            lookup,
            path as usize,
            size as usize,
            open,
            rights as usize,
            ALL_RIGHTS as usize,
            file_flags,
            RESULT as usize,
        )
    };
    if error != 0 { failed(error) } else { get32(RESULT) as i64 }
}

pub fn linux_open(path: u64, flags: u64, mode: u64, size: u64) -> i64 {
    linux_openat(AT_FDCWD, path, flags, mode, size)
}

/// Writes Linux's `struct stat` for the description that WASI gave.
fn describe(buffer: u64) {
    fill(buffer, 144);
    let mode = match get8(FILESTAT + 16) {
        1 => 0o060000 | 0o660,
        2 => 0o020000 | 0o620,
        3 => 0o040000 | 0o755,
        4 => 0o100000 | 0o644,
        5 | 6 => 0o140000 | 0o644,
        7 => 0o120000 | 0o777,
        _ => 0,
    };
    let size = get(FILESTAT + 32);
    put(buffer, get(FILESTAT));
    put(buffer + 8, get(FILESTAT + 8));
    put(buffer + 16, get(FILESTAT + 24));
    put32(buffer + 24, mode);
    put(buffer + 48, size);
    put(buffer + 56, 4096);
    put(buffer + 64, (size + 511) / 512);
    let mut index = 0;
    while index < 3 {
        let time = get(FILESTAT + 40 + index * 8);
        put(buffer + 72 + index * 16, time / 1_000_000_000);
        put(buffer + 80 + index * 16, time % 1_000_000_000);
        index += 1;
    }
}

pub fn linux_fstat(file: u64, buffer: u64) -> i64 {
    let error = unsafe { raw::fd_filestat_get(file as usize, FILESTAT as usize) };
    if error != 0 {
        return failed(error);
    }
    describe(buffer);
    0
}

fn look(folder: u64, path: u64, size: u64, follows: bool) -> i64 {
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    let lookup = if follows { 1 } else { 0 };
    let error = unsafe {
        raw::path_filestat_get(folder as usize, lookup, path as usize, size as usize, FILESTAT as usize)
    };
    failed(error)
}

pub fn linux_newfstatat(folder: u64, path: u64, buffer: u64, flags: u64, size: u64) -> i64 {
    let error = look(folder, path, size, flags & AT_SYMLINK_NOFOLLOW == 0);
    if error != 0 {
        return error;
    }
    describe(buffer);
    0
}

pub fn linux_stat(path: u64, buffer: u64, size: u64) -> i64 {
    linux_newfstatat(AT_FDCWD, path, buffer, 0, size)
}

pub fn linux_lstat(path: u64, buffer: u64, size: u64) -> i64 {
    linux_newfstatat(AT_FDCWD, path, buffer, AT_SYMLINK_NOFOLLOW, size)
}

pub fn linux_faccessat2(folder: u64, path: u64, mode: u64, flags: u64, size: u64) -> i64 {
    let _ = mode;
    look(folder, path, size, flags & AT_SYMLINK_NOFOLLOW == 0)
}

pub fn linux_faccessat(folder: u64, path: u64, mode: u64, size: u64) -> i64 {
    linux_faccessat2(folder, path, mode, 0, size)
}

pub fn linux_access(path: u64, mode: u64, size: u64) -> i64 {
    linux_faccessat2(AT_FDCWD, path, mode, 0, size)
}

pub fn linux_unlinkat(folder: u64, path: u64, flags: u64, size: u64) -> i64 {
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    let (folder, path, size) = (folder as usize, path as usize, size as usize);
    unsafe {
        if flags & AT_REMOVEDIR != 0 {
            failed(raw::path_remove_directory(folder, path, size))
        } else {
            failed(raw::path_unlink_file(folder, path, size))
        }
    }
}

pub fn linux_unlink(path: u64, size: u64) -> i64 {
    linux_unlinkat(AT_FDCWD, path, 0, size)
}

pub fn linux_rmdir(path: u64, size: u64) -> i64 {
    linux_unlinkat(AT_FDCWD, path, AT_REMOVEDIR, size)
}

pub fn linux_mkdirat(folder: u64, path: u64, mode: u64, size: u64) -> i64 {
    let _ = mode;
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    unsafe { failed(raw::path_create_directory(folder as usize, path as usize, size as usize)) }
}

pub fn linux_mkdir(path: u64, mode: u64, size: u64) -> i64 {
    linux_mkdirat(AT_FDCWD, path, mode, size)
}

pub fn linux_renameat2(
    folder: u64,
    path: u64,
    new_folder: u64,
    new_path: u64,
    flags: u64,
    size: u64,
    new_size: u64,
) -> i64 {
    if flags != 0 {
        return -EINVAL;
    }
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    // The second path may need the room that holds a folder's name, so the first may not use it.
    if path == NAME {
        return -EINVAL;
    }
    let (new_folder, new_path, new_size) = match resolve(new_folder, new_path, new_size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    unsafe {
        failed(raw::path_rename(
            folder as usize,
            path as usize,
            size as usize,
            new_folder as usize,
            new_path as usize,
            new_size as usize,
        ))
    }
}

pub fn linux_renameat(folder: u64, path: u64, new_folder: u64, new_path: u64, size: u64, new_size: u64) -> i64 {
    linux_renameat2(folder, path, new_folder, new_path, 0, size, new_size)
}

pub fn linux_rename(path: u64, new_path: u64, size: u64, new_size: u64) -> i64 {
    linux_renameat2(AT_FDCWD, path, AT_FDCWD, new_path, 0, size, new_size)
}

const AT_EMPTY_PATH: u64 = 0x1000;

/// Writes Linux's `struct statx` for the description that WASI gave.
fn describe_fully(buffer: u64) {
    // The other form has the same facts, so this reads them from one.
    let other = FILESTAT + 64;
    describe(other);
    fill(buffer, 256);
    put32(buffer, 0x7ff);
    put32(buffer + 4, 4096);
    put32(buffer + 16, get(other + 16));
    put8(buffer + 28, get8(other + 24));
    put8(buffer + 29, get8(other + 25));
    put(buffer + 32, get(other + 8));
    put(buffer + 40, get(other + 48));
    put(buffer + 48, get(other + 64));
    // The times of the last access, of the creation, of the last change and of the last write.
    for (to, from) in [(64, 72), (96, 104), (112, 88)] {
        put(buffer + to, get(other + from));
        put32(buffer + to + 8, get(other + from + 8));
    }
}

pub fn linux_statx(folder: u64, path: u64, flags: u64, mask: u64, buffer: u64, size: u64) -> i64 {
    let _ = mask;
    let error = if flags & AT_EMPTY_PATH != 0 && trimmed(path, size) == 0 {
        unsafe { failed(raw::fd_filestat_get(folder as usize, FILESTAT as usize)) }
    } else {
        look(folder, path, size, flags & AT_SYMLINK_NOFOLLOW == 0)
    };
    if error != 0 {
        return error;
    }
    describe_fully(buffer);
    0
}

// ---- Folders

/// Where the reading of each open folder is: 16 pairs of a file, plus one, and WASI's cookie.
const PLACES: u64 = 640;

fn place_of(file: u64) -> Option<u64> {
    slot_with(file + 1)
}

fn slot_with(mark: u64) -> Option<u64> {
    let mut index = 0;
    while index < 16 {
        if get(PLACES + index * 16) == mark {
            return Some(PLACES + index * 16);
        }
        index += 1;
    }
    None
}

fn forget_place(file: u64) {
    if let Some(place) = place_of(file) {
        put(place, 0);
        put(place + 8, 0);
    }
}

/// Reads entries of a folder as Linux's `struct linux_dirent64`, from where the last call stopped.
pub fn linux_getdents64(file: u64, buffer: u64, size: u64) -> i64 {
    let place = match (place_of(file), slot_with(0)) {
        (Some(place), _) | (None, Some(place)) => place,
        (None, None) => return -EINVAL,
    };
    let cookie = if get(place) == file + 1 { get(place + 8) } else { 0 };
    let room = map_pages(8192);
    if room == 0 {
        return -12;
    }
    let error = unsafe { raw::fd_readdir(file as usize, room as usize, 8192, cookie as usize, RESULT as usize) };
    if error != 0 {
        unmap_pages(room, 8192);
        return failed(error);
    }
    let used = get32(RESULT);
    let (mut from, mut to, mut next) = (0, 0, cookie);
    while from + 24 <= used {
        let entry = room + from;
        let name_size = get32(entry + 16);
        if from + 24 + name_size > used {
            break;
        }
        let record = (19 + name_size + 1 + 7) / 8 * 8;
        if to + record > size {
            break;
        }
        let out = buffer + to;
        fill(out, record);
        put(out, get(entry + 8));
        put(out + 8, get(entry));
        put8(out + 16, record & 255);
        put8(out + 17, record >> 8);
        let kind = match get8(entry + 20) {
            1 => 6,
            2 => 2,
            3 => 4,
            4 => 8,
            5 | 6 => 12,
            7 => 10,
            _ => 0,
        };
        put8(out + 18, kind);
        let mut index = 0;
        while index < name_size {
            put8(out + 19 + index, get8(entry + 24 + index));
            index += 1;
        }
        next = get(entry);
        from += 24 + name_size;
        to += record;
    }
    unmap_pages(room, 8192);
    put(place, file + 1);
    put(place + 8, next);
    to as i64
}

/// A list of buffers, each an address and a size in 16 bytes, as WASI's list of 8 bytes each. Linux
/// uses the first 1024, and so does this.
fn transfer_list(file: u64, list: u64, count: u64, offset: Option<u64>, writes: bool) -> i64 {
    let file = led(file);
    let count = if count > 1024 { 1024 } else { count };
    if count == 0 {
        // A file that isn't open still fails.
        let error = unsafe { raw::fd_fdstat_get(file as usize, FILESTAT as usize) };
        return failed(error);
    }
    let bytes = count * 8;
    let narrow = map_pages(bytes);
    if narrow == 0 {
        return -12;
    }
    let (mut index, mut total) = (0, 0);
    while index < count {
        let size = get(list + index * 16 + 8);
        let size = if total + size > MOST { MOST - total } else { size };
        put32(narrow + index * 8, get(list + index * 16));
        put32(narrow + index * 8 + 4, size);
        total += size;
        index += 1;
    }
    let (file, vector, result) = (file as usize, narrow as usize, RESULT as usize);
    let error = unsafe {
        match (offset, writes) {
            (None, true) => raw::fd_write(file, vector, count as usize, result),
            (None, false) => raw::fd_read(file, vector, count as usize, result),
            (Some(offset), true) => raw::fd_pwrite(file, vector, count as usize, offset as usize, result),
            (Some(offset), false) => raw::fd_pread(file, vector, count as usize, offset as usize, result),
        }
    };
    unmap_pages(narrow, bytes);
    if error != 0 { refused(error) } else { get32(RESULT) as i64 }
}

pub fn linux_writev(file: u64, list: u64, count: u64) -> i64 {
    transfer_list(file, list, count, None, true)
}

pub fn linux_readv(file: u64, list: u64, count: u64) -> i64 {
    transfer_list(file, list, count, None, false)
}

pub fn linux_pwritev(file: u64, list: u64, count: u64, offset: u64) -> i64 {
    transfer_list(file, list, count, Some(offset), true)
}

pub fn linux_preadv(file: u64, list: u64, count: u64, offset: u64) -> i64 {
    transfer_list(file, list, count, Some(offset), false)
}

/// The flags of an open file: that it reads and writes, and whether it appends and blocks.
pub fn linux_fcntl_getfl(file: u64, command: u64) -> i64 {
    let _ = command;
    let error = unsafe { raw::fd_fdstat_get(file as usize, FILESTAT as usize) };
    if error != 0 {
        return failed(error);
    }
    let flags = get8(FILESTAT + 2);
    let mut found = 2;
    if flags & 1 != 0 {
        found |= 0x400;
    }
    if flags & 4 != 0 {
        found |= 0x800;
    }
    found
}

/// No file is passed on to another program, so the flag for that is never set.
pub fn linux_fcntl_getfd(file: u64, command: u64) -> i64 {
    let _ = command;
    let error = unsafe { raw::fd_fdstat_get(file as usize, FILESTAT as usize) };
    failed(error)
}

pub fn linux_fcntl_setfd(file: u64, command: u64, flags: u64) -> i64 {
    let _ = flags;
    linux_fcntl_getfd(file, command)
}

pub fn linux_sync() -> i64 {
    0
}

/// Reads where a link points, into a buffer, and gives how many bytes that took.
pub fn linux_readlinkat(folder: u64, path: u64, buffer: u64, room: u64, size: u64) -> i64 {
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    let error = unsafe {
        raw::path_readlink(folder as usize, path as usize, size as usize, buffer as usize, room as usize, RESULT as usize)
    };
    if error != 0 { failed(error) } else { get32(RESULT) as i64 }
}

pub fn linux_readlink(path: u64, buffer: u64, room: u64, size: u64) -> i64 {
    linux_readlinkat(AT_FDCWD, path, buffer, room, size)
}

/// Makes a link that points at a target, which is kept as it is written.
pub fn linux_symlinkat(target: u64, folder: u64, path: u64, target_size: u64, size: u64) -> i64 {
    let target_size = trimmed(target, target_size);
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    unsafe {
        failed(raw::path_symlink(target as usize, target_size as usize, folder as usize, path as usize, size as usize))
    }
}

pub fn linux_symlink(target: u64, path: u64, target_size: u64, size: u64) -> i64 {
    linux_symlinkat(target, AT_FDCWD, path, target_size, size)
}

/// Gives a file another name.
pub fn linux_linkat(
    folder: u64,
    path: u64,
    new_folder: u64,
    new_path: u64,
    flags: u64,
    size: u64,
    new_size: u64,
) -> i64 {
    let (folder, path, size) = match resolve(folder, path, size) {
        Ok(found) => found,
        Err(error) => return error,
    };
    // The first path may be in the scratch name, which the second would overwrite.
    let kept = map_pages(size);
    if kept == 0 {
        return -12;
    }
    copy(kept, path, size);
    let done = match resolve(new_folder, new_path, new_size) {
        Ok((new_folder, new_path, new_size)) => {
            let follows = if flags & 0x400 != 0 { 1 } else { 0 };
            unsafe {
                failed(raw::path_link(
                    folder as usize,
                    follows,
                    kept as usize,
                    size as usize,
                    new_folder as usize,
                    new_path as usize,
                    new_size as usize,
                ))
            }
        }
        Err(error) => error,
    };
    unmap_pages(kept, size);
    done
}

pub fn linux_link(path: u64, new_path: u64, size: u64, new_size: u64) -> i64 {
    linux_linkat(AT_FDCWD, path, AT_FDCWD, new_path, 0, size, new_size)
}
