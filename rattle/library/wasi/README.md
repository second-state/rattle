# `wasi`: the runtime of a WebAssembly program

A program that the [WebAssembly backend](../../compiler/backend/wasm) compiles has this crate in it. The library is the same as on Linux: it asks for Linux's system calls by name, and here each of those is a function, `linux_NAME`, that answers with WASI preview 1. A call that has no function returns `ENOSYS`.

**No theorem covers it.** The crate is in the [Rust dialect](../../tests/dialect/README.md), and its arguments and results are all 64-bit words, as the backend passes them.

Only the standard library can declare an intrinsic or a system call. So `raw.rs` writes each function that the backend supplies with a body that never returns, and the backend, which knows them by name, gives each its instructions in place of that body:

| In `wasi::raw` | Is |
|---|---|
| A function named as an import of `wasi_snapshot_preview1` | A call to that import |
| `memory_grow`, `memory_size`, `memory_fill` | Those instructions |

A module imports only the functions that its code calls.

## What it answers

| Linux | With |
|---|---|
| `read`, `write`, `pread64`, `pwrite64`, `lseek`, `close`, `fsync`, `fdatasync`, `ftruncate` | `fd_read` and the like |
| `openat`, `open`, `mkdirat`, `unlinkat`, `renameat2`, `faccessat2`, and their older forms | `path_open` and the like, under a preopened folder |
| `fstat`, `newfstatat`, `stat`, `lstat`, `statx` | `fd_filestat_get`, `path_filestat_get` |
| `getdents64` | `fd_readdir` |
| `readv`, `writev`, `preadv`, `pwritev` | The same, with the list made of 32-bit pointers |
| `chdir`, `getcwd` | A path that the library keeps, which starts each relative path |
| `readlink`, `symlink`, `link` and their `at` forms | `path_readlink`, `path_symlink`, `path_link` |
| `dup2`, `dup3` | Only between the three standard files: reads and writes of one go to the other |
| `getuid`, `getppid`, `umask`, `uname`, `sched_getaffinity` and the like | Fixed answers: user 0, one processor |
| `clock_gettime`, `clock_getres`, `time`, `nanosleep`, `clock_nanosleep` | `clock_time_get`, `poll_oneoff` |
| `getrandom` | `random_get` |
| `exit_group` | `proc_exit` |
| `poll` | `poll_oneoff` |
| `socket`, `bind`, `listen`, `accept`, `accept4`, `connect`, `recvfrom`, `sendto`, `shutdown`, `getsockname`, `getpeername`, some of `setsockopt` and `getsockopt`, `ioctl(FIONBIO)` | [WasmEdge's sockets](#sockets) |

The intrinsics `MapPages`, `UnmapPages` and `RemapPages` are `map_pages` and the like in `pages.rs`, which keep a list of free pages over `memory.grow`. Memory never shrinks.

A path is looked up under the preopened folder whose name is its longest prefix. WasmEdge names a folder without the slash that starts its path, so names are compared without it. A relative path is under the one named `.`, so `wasmedge --dir .:.` gives a program its working folder. With only that folder, a path from the root is one from it.

A call that WASI has nothing for returns `ENOSYS`, and the step that builds the program names each one that the program can make. Among them are `pipe2`, `socketpair`, `chmod`, `chown`, `flock` and `copy_file_range`. A file has no mode and no owner here, and `/dev` and `/proc` aren't there unless the host passes them.

## Sockets

WASI preview 1 has no sockets. [WasmEdge](https://github.com/WasmEdge/WasmEdge) adds them to the same import module, as `sock_open`, `sock_bind` and so on, and `sockets.rs` is written to those. So `std::net` works in WasmEdge, and a program that uses it doesn't load in a host without them. A program that opens no socket imports none of them, and runs anywhere.

- There is one thread, so a server answers one connection at a time, unless it polls.
- Only IPv4 and IPv6 addresses are known, so there are no Unix sockets and no `socketpair`.
- `TCP_NODELAY` and `SO_REUSEPORT` are accepted and do nothing.
- A datagram is sent by connecting the socket to its target first.

## The files

| File | What it has |
|---|---|
| `raw.rs` | The intrinsics and the imports |
| `memory.rs` | Reads and writes of linear memory, and the scratch space below address 1024 |
| `pages.rs` | The pages of the heap |
| `calls.rs` | The start of a program, its exit, clocks, random bytes, and the errors' numbers |
| `files.rs` | Files and folders |
| `sockets.rs` | Sockets and `poll` |
| `bits.rs`, `wide.rs`, `sha256.rs` | Arithmetic that WebAssembly has no instruction for, which the backend calls |
