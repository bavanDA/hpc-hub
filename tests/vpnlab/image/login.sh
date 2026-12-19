#!/bin/sh
# The cluster's login node on the campus network: OpenSSH's sshd, the password and Duo through PAM to the lab's
# Duo (pam_radius_auth, as a Duo authentication proxy is used), and the banner file the maintenance switch fills.
set -eu
ssh-keygen -A >/dev/null
id "$LAB_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$LAB_USER"
usermod -p '*' "$LAB_USER"
printf '%s %s 60\n' "$LAB_DUO_IP" "$LAB_RADIUS_SECRET" > /etc/pam_radius_auth.conf
chmod 600 /etc/pam_radius_auth.conf
mkdir -p /run/sshd /run/lab
# When Duo says no (denied, timed out, account disabled), pam_duo shows why and pam_radius_auth doesn't: this asks
# the lab's Duo what it said, for PAM to show (sshd sends it as text with no question, as with pam_duo). Written
# here so the address is in it: pam_exec gives the program only PAM's environment.
cat > /run/lab/duo-said <<SAID
#!/bin/sh
exec curl -sfG --max-time 5 --data-urlencode origin=ssh --data-urlencode "user=\$PAM_USER" "http://$LAB_DUO_IP:8080/said"
SAID
chmod 755 /run/lab/duo-said
cat > /etc/pam.d/sshd <<'PAM'
auth [success=done default=ignore] pam_radius_auth.so
auth optional pam_exec.so stdout quiet /run/lab/duo-said
auth requisite pam_deny.so
account required pam_permit.so
session required pam_permit.so
PAM
: > /run/lab/banner
exec /usr/sbin/sshd -D -e -f /lab/src/configs/sshd_config
