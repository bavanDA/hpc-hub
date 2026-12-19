#!/bin/sh
# The cluster's login node on the campus network: OpenSSH's sshd, the password and Duo through PAM to the lab's
# Duo (pam_radius_auth, as a Duo authentication proxy is used), and the banner file the maintenance switch fills.
set -eu
ssh-keygen -A >/dev/null
id "$LAB_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$LAB_USER"
usermod -p '*' "$LAB_USER"
printf '%s %s 60\n' "$LAB_DUO_IP" "$LAB_RADIUS_SECRET" > /etc/pam_radius_auth.conf
chmod 600 /etc/pam_radius_auth.conf
cat > /etc/pam.d/sshd <<'PAM'
auth required pam_radius_auth.so
account required pam_permit.so
session required pam_permit.so
PAM
mkdir -p /run/sshd /run/lab
: > /run/lab/banner
exec /usr/sbin/sshd -D -e -f /lab/src/configs/sshd_config
