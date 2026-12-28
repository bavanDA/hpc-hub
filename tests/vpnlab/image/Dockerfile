# One image for every box of the VPN lab (tests/vpnlab/compose.yml): ocserv 1.6 (browser sign-in over OIDC, the
# Cisco sso-v2 flow, needs 1.6.0 and GnuTLS 3.8.2: Debian forky has both and builds it with -Doidc-auth=enabled),
# OpenSSH's sshd with pam_radius_auth for the login node, dnsmasq for the campus DNS, and python3 for the small
# fakes (Duo, the identity provider, the AnyConnect quirks gateway), with pyrad for the fake Duo's RADIUS packets.
# From ECR's copy of Docker's official images: no Docker Hub pull limit on GitHub's shared runners.
# The digest is moved by Dependabot (.github/dependabot.yml).
FROM public.ecr.aws/docker/library/debian:forky@sha256:d284dd278f6a1c62dccd4ec5f6a3fe6a4f332ffc73a9d9cc402886177026e754

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ocserv openssh-server libpam-radius-auth dnsmasq python3 python3-cryptography python3-pyrad \
      iptables iproute2 procps ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && ocserv --version | head -1
