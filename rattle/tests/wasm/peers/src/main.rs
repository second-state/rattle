// SPDX-License-Identifier: Apache-2.0

//! What a socket knows of the other end, on WasmEdge as on Linux: who sent each datagram to a socket that
//! has no peer, that sending to an address gives the socket no peer, that a refused connection is reported
//! as one, and that no option is taken for set when it isn't.

use std::io::{self, ErrorKind};
use std::net::{SocketAddr, TcpListener, TcpStream, UdpSocket};
use std::time::Duration;

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

/// Two senders and one receiver, each bound to `host`, which is an address of this machine.
fn senders(host: &str) -> io::Result<()> {
    let bound = || UdpSocket::bind((host, 0));
    let (first, second, receiver) = (bound()?, bound()?, bound()?);
    let to = receiver.local_addr()?;
    let mut buffer = [0; 32];

    first.send_to(b"from the first", to)?;
    let (count, from) = receiver.peek_from(&mut buffer)?;
    println!("peeked: {}, from its sender: {}", text(&buffer[..count]), from == first.local_addr()?);
    let (count, from) = receiver.recv_from(&mut buffer)?;
    println!("received: {}, from its sender: {}", text(&buffer[..count]), from == first.local_addr()?);

    second.send_to(b"from the second", to)?;
    let (count, from) = receiver.recv_from(&mut buffer)?;
    println!("received: {}, from its sender: {}", text(&buffer[..count]), from == second.local_addr()?);

    // Sending to an address gives a socket no peer: it has none afterwards, and still hears from anyone.
    receiver.send_to(b"an answer", first.local_addr()?)?;
    println!("no peer after sending: {}", receiver.peer_addr().is_err());
    let (count, from) = first.recv_from(&mut buffer)?;
    println!("received: {}, from its sender: {}", text(&buffer[..count]), from == to);
    second.send_to(b"from the second again", to)?;
    let (count, from) = receiver.recv_from(&mut buffer)?;
    println!("received: {}, from its sender: {}", text(&buffer[..count]), from == second.local_addr()?);

    // A socket with a peer keeps it when it sends elsewhere, and hears from the peer alone.
    first.connect(to)?;
    first.send_to(b"elsewhere", second.local_addr()?)?;
    println!("the peer stays: {}", first.peer_addr()? == to);
    let (count, from) = second.recv_from(&mut buffer)?;
    println!("received: {}, from its sender: {}", text(&buffer[..count]), from == first.local_addr()?);
    first.send(b"to the peer")?;
    let (count, from) = receiver.recv_from(&mut buffer)?;
    println!("received: {}, from its sender: {}", text(&buffer[..count]), from == first.local_addr()?);
    Ok(())
}

/// A port of this machine that nothing listens on: one that a listener had, and gave up.
fn closed_port() -> io::Result<SocketAddr> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    listener.local_addr()
}

fn refusals() -> io::Result<()> {
    let nowhere = closed_port()?;
    let kind = TcpStream::connect(nowhere).unwrap_err().kind();
    println!("a refused connection: {}", kind == ErrorKind::ConnectionRefused);
    // With a timeout, the socket doesn't block, and the refusal is the error that the socket keeps.
    let kind = TcpStream::connect_timeout(&nowhere, Duration::from_secs(5)).unwrap_err().kind();
    println!("a refused connection, with a timeout: {}", kind == ErrorKind::ConnectionRefused);
    Ok(())
}

fn options() -> io::Result<()> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let client = TcpStream::connect(listener.local_addr()?)?;
    // A host that can't send small writes at once has to say so. Where the option is set, it reads as set.
    let is_honest = match client.set_nodelay(true) {
        Ok(()) => client.nodelay()?,
        Err(error) => error.kind() == ErrorKind::Unsupported,
    };
    println!("an option is set, or refused: {is_honest}");
    Ok(())
}

fn main() -> io::Result<()> {
    println!("IPv4");
    senders("127.0.0.1")?;
    println!("IPv6");
    senders("::1")?;
    refusals()?;
    options()
}
