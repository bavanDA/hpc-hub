#!/bin/sh
# A VPN gateway: ocserv with the lab's certificate authority trusted (the identity provider's metadata comes over
# HTTPS), NAT from its address pool to the campus network, and two empty chains the fault switches fill: LAB
# (forwarded traffic, the tunnel's data) and LABIN (what reaches the gateway itself: TLS, DTLS).
set -eu
name="$1"
pool="$2"
cp /lab/run/certs/ca.pem /usr/local/share/ca-certificates/vpnlab.crt
update-ca-certificates >/dev/null 2>&1
campus=$(ip -o -4 addr show | awk '$4 ~ /^10\.20\./ {print $2; exit}')
iptables -t nat -A POSTROUTING -s "$pool" -o "$campus" -j MASQUERADE
iptables -N LAB
iptables -I FORWARD -j LAB
iptables -N LABIN
iptables -I INPUT -j LABIN
mkdir -p /run/ocserv /run/lab
: > /run/lab/sessions.log
exec ocserv -f -d 3 -c "/lab/run/$name.conf"
