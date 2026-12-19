# The fake cluster: every container runs this image in one role (entrypoint.sh). Slurm 26.05 on Rocky Linux 9, as
# Wulver runs, from giovtorres/slurm-docker-cluster (MIT), pinned by digest; this adds MariaDB, tmux, the Duo
# stand-in, the people and the site's quirks.
FROM giovtorres/slurm-docker-cluster:26.05.5-3.0.2@sha256:947fca3c27d78abcdf97f21639e3483a2d6c0569ec812cb514e9cdf2526e0d90

RUN dnf -y install mariadb-server tmux pam-devel \
    && dnf clean all && rm -rf /var/cache/dnf

COPY pam_fakeduo.c /tmp/pam_fakeduo.c
RUN gcc -shared -fPIC -O2 -Wall -Wextra -Werror -o /usr/lib64/security/pam_fakeduo.so /tmp/pam_fakeduo.c -lpam \
    && rm /tmp/pam_fakeduo.c

# Slurm's commands only on a login shell's PATH (slurm-path.sh), as a module puts them on some clusters
RUN mkdir -p /opt/slurm/bin \
    && for f in $(rpm -ql slurm slurm-contribs | grep '^/usr/bin/'); do mv "$f" /opt/slurm/bin/; done
COPY slurm-path.sh /etc/profile.d/zz-slurm.sh

# no Node.js, as on most clusters (agents that need it bring their own)
RUN ! command -v node

# this image's own keys, not the ones published with the base image: munge's, and the SSH host key every node shares
# (so ssh from the login node to a compute node checks it, as /etc/ssh/ssh_known_hosts does on a real cluster)
RUN /sbin/create-munge-key -f \
    && rm -f /etc/ssh/ssh_host_* && ssh-keygen -q -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key \
    && echo "* $(cat /etc/ssh/ssh_host_ed25519_key.pub)" > /etc/ssh/ssh_known_hosts

COPY slurm.conf gres.conf slurmdbd.conf /etc/slurm/
RUN chown slurm:slurm /etc/slurm/slurmdbd.conf && chmod 600 /etc/slurm/slurmdbd.conf \
    && rm -f /etc/slurm/job_submit.lua

COPY sshd_config.login sshd_config.node /etc/ssh/
COPY pam-sshd /etc/pam.d/sshd

# Made-up people (accounts.sh says what each has in Slurm); every password is "pw". Each has a key for ssh between
# the cluster's own nodes, as clusters set up for you.
RUN groupadd -g 2000 lab \
    && for u in jdoe:2001 asmith:2002 kdoe:2003 cdoe:2004 mdoe:2005 ndoe:2006; do \
         name=${u%:*}; uid=${u#*:}; \
         useradd -m -u "$uid" -g lab -s /bin/bash "$name"; \
         echo "$name:pw" | chpasswd; \
         install -d -m 700 -o "$name" -g lab "/home/$name/.ssh"; \
         su "$name" -c "ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519"; \
         cp "/home/$name/.ssh/id_ed25519.pub" "/home/$name/.ssh/authorized_keys"; \
         chown "$name:lab" "/home/$name/.ssh/authorized_keys"; chmod 600 "/home/$name/.ssh/authorized_keys"; \
       done

COPY accounts.sh /usr/local/sbin/fake-accounts
COPY entrypoint.sh /usr/local/sbin/fake-entrypoint
RUN chmod 755 /usr/local/sbin/fake-accounts /usr/local/sbin/fake-entrypoint

ENTRYPOINT ["/usr/local/sbin/fake-entrypoint"]
