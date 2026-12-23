// SPDX-License-Identifier: Apache-2.0

//! One thread talks to itself over each kind of socket that WebAssembly has on WasmEdge: a stream and
//! datagrams over IPv4, and a stream over a path. Its argument is a directory for that path.

use std::io::{self, ErrorKind, Read, Write};
use std::net::{TcpListener, TcpStream, UdpSocket};
use std::os::unix::net::{UnixListener, UnixStream};

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

fn streams() -> io::Result<()> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let address = listener.local_addr()?;
    let mut client = TcpStream::connect(address)?;
    let (mut server, peer) = listener.accept()?;
    println!("a stream's ends know each other: {} {}", peer == client.local_addr()?, client.peer_addr()? == address);

    client.write_all(b"over a stream")?;
    let (mut seen, mut buffer) = ([0; 4], [0; 32]);
    let count = server.peek(&mut seen)?;
    println!("peeked: {}", text(&seen[..count]));
    let count = server.read(&mut buffer)?;
    println!("read: {}", text(&buffer[..count]));

    server.set_nonblocking(true)?;
    println!("nothing more: {}", server.read(&mut buffer).unwrap_err().kind() == ErrorKind::WouldBlock);
    server.set_nonblocking(false)?;
    drop(client);
    println!("after the other end closed: {:?}", server.read(&mut buffer)?);
    println!("no error is kept: {}", server.take_error()?.is_none());
    Ok(())
}

fn datagrams() -> io::Result<()> {
    let (near, far) = (UdpSocket::bind("127.0.0.1:0")?, UdpSocket::bind("127.0.0.1:0")?);
    let mut buffer = [0; 32];
    println!("sent: {}", near.send_to(b"a datagram", far.local_addr()?)?);
    let (count, from) = far.peek_from(&mut buffer)?;
    println!("peeked: {} from its sender: {}", text(&buffer[..count]), from == near.local_addr()?);
    let (count, from) = far.recv_from(&mut buffer)?;
    println!("received: {} from its sender: {}", text(&buffer[..count]), from == near.local_addr()?);

    // An answer goes to where the first one came from, with no connection.
    far.send_to(b"an answer", from)?;
    let (count, from) = near.recv_from(&mut buffer)?;
    println!("received: {} from its sender: {}", text(&buffer[..count]), from == far.local_addr()?);

    println!("broadcasts: {}", near.broadcast()?);
    near.set_broadcast(true)?;
    println!("broadcasts: {}", near.broadcast()?);
    Ok(())
}

fn paths(folder: &str) -> io::Result<()> {
    // The address of a socket has room for a path of 107 bytes, and a test's directory can be longer.
    let mut path = format!("{folder}/socket");
    if path.len() > 100 {
        path = format!("/tmp/rattle-sockets-{}", std::process::id());
    }
    let listener = UnixListener::bind(&path)?;
    let mut client = UnixStream::connect(&path)?;
    let (mut server, _) = listener.accept()?;
    client.write_all(b"over a path")?;
    let mut buffer = [0; 32];
    let count = server.read(&mut buffer)?;
    println!("read: {}", text(&buffer[..count]));
    server.write_all(b"and back")?;
    let count = client.read(&mut buffer)?;
    println!("read: {}", text(&buffer[..count]));
    std::fs::remove_file(&path)
}

fn main() -> io::Result<()> {
    let folder = std::env::args().nth(1).expect("the argument is a directory");
    streams()?;
    datagrams()?;
    paths(&folder)
}
