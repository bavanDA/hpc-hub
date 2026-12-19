# The login node: a password then Duo, both over keyboard-interactive (PAM), as on Wulver; SSH keys work too
Port 22
HostKey /etc/ssh/ssh_host_ed25519_key
UsePAM yes
KbdInteractiveAuthentication yes
PasswordAuthentication no
PubkeyAuthentication yes
PermitRootLogin no
# the banner a maintenance window shows (tests write it); no file, no banner
Banner /var/lib/fakeduo/banner
PrintMotd no
AllowTcpForwarding yes
X11Forwarding no
ClientAliveInterval 60
Subsystem sftp internal-sftp
