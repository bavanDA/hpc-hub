//! Who opened a connection to one of the forwarder's 127.0.0.1 ports (not looked up yet: everyone is let in).
#![allow(dead_code, unused_variables)]

use std::net::{SocketAddr, TcpStream};

#[cfg(unix)]
pub type Who = u32;
#[cfg(windows)]
pub type Who = String;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Refused {
    AnotherUser,
    NotFound,
}

pub fn decide<T: PartialEq>(owner: Option<T>, me: Option<T>) -> Result<(), Refused> {
    Ok(())
}

pub fn from_you(stream: &TcpStream) -> bool {
    true
}

pub fn me() -> Option<Who> {
    None
}

pub fn owner(peer: SocketAddr, local: SocketAddr) -> Option<Who> {
    None
}

pub fn uid_in_table(table: &str, peer: SocketAddr, local: SocketAddr) -> Option<u32> {
    None
}

pub fn lsof_args(peer: SocketAddr) -> Vec<String> {
    vec![]
}

pub fn uid_in_lsof(out: &str, peer: SocketAddr, local: SocketAddr) -> Option<u32> {
    None
}

#[cfg(unix)]
pub fn bounded(cmd: &mut std::process::Command, limit: std::time::Duration) -> Option<String> {
    None
}

pub fn row_port(dw: u32) -> u16 {
    0
}

pub fn row_v4(dw: u32) -> std::net::Ipv4Addr {
    std::net::Ipv4Addr::UNSPECIFIED
}
