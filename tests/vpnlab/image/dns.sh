#!/bin/sh
# The campus DNS (dns.example.edu), reached only through the VPN: the login node's campus address.
exec dnsmasq --no-daemon --no-resolv --no-hosts --log-queries --log-facility=- --bind-interfaces \
    --listen-address=10.20.0.53 --address=/login.example.edu/10.20.0.11 --address=/dns.example.edu/10.20.0.53
