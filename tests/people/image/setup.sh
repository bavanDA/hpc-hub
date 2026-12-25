#!/bin/sh
# The packages, sshd as each system ships it (keys only, as on most rented servers), and three made-up accounts:
# jdoe    uses sudo without a password
# asmith  uses sudo with the password "pw"
# ndoe    can't use sudo
set -eu
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -qy --no-install-recommends openssh-server sudo procps
  # who signed in last: Debian 13 has it in packages of its own (a normal install brings them)
  apt-get install -qy --no-install-recommends libpam-lastlog2 lastlog2 wtmpdb libpam-wtmpdb 2>/dev/null || true
  rm -rf /var/lib/apt/lists/*
  admin=sudo
else
  dnf -qy install openssh-server sudo procps-ng util-linux passwd
  dnf -q clean all
  admin=wheel
fi
mkdir -p /run/sshd
ssh-keygen -A >/dev/null
# a container has no audit session to set
sed -i '/pam_loginuid.so/d' /etc/pam.d/*
mkdir -p /etc/ssh/sshd_config.d
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' > /etc/ssh/sshd_config.d/00-keys-only.conf
grep -q '^Include /etc/ssh/sshd_config.d' /etc/ssh/sshd_config \
  || sed -i '1i Include /etc/ssh/sshd_config.d/*.conf' /etc/ssh/sshd_config
for who in jdoe:Jane_Doe asmith:Ann_Smith ndoe:Nora_Doe; do
  user=${who%:*}
  userdel -r ubuntu 2>/dev/null || true  # the ubuntu image's own account has uid 1000
  useradd -m -s /bin/bash -c "$(echo "${who#*:}" | tr _ ' ')" "$user"
done
usermod -aG "$admin" jdoe
usermod -aG "$admin" asmith
echo 'asmith:pw' | chpasswd
echo 'jdoe ALL=(ALL:ALL) NOPASSWD: ALL' > /etc/sudoers.d/jdoe
chmod 440 /etc/sudoers.d/jdoe
