#!/bin/bash
# One image, one role per container: dbd (MariaDB and slurmdbd), ctld (slurmctld, then the accounts and the node
# states), node (slurmd and sshd, for HPC Hub's ssh to its job's node), login (sshd with password and Duo).
set -euo pipefail
role=${1:?role: dbd, ctld, node or login}

wait_port() {  # host port
    for _ in $(seq 1 300); do
        if (exec 3<>"/dev/tcp/$1/$2") 2>/dev/null; then return 0; fi
        sleep 1
    done
    echo "fake cluster: $1:$2 never answered" >&2
    return 1
}

host_key() {
    # the same login key on every run (tests/cluster/conftest.py makes it), so a person's known_hosts never sees it change
    if [ -n "${FAKE_HOST_KEY:-}" ]; then
        printf '%s\n' "$FAKE_HOST_KEY" > /etc/ssh/ssh_host_ed25519_key
        chmod 600 /etc/ssh/ssh_host_ed25519_key
        ssh-keygen -y -f /etc/ssh/ssh_host_ed25519_key > /etc/ssh/ssh_host_ed25519_key.pub
    fi
}

gosu munge /usr/sbin/munged

case "$role" in
dbd)
    if [ ! -d /var/lib/mysql/mysql ]; then
        mysql_install_db --user=mysql --datadir=/var/lib/mysql >/dev/null
    fi
    /usr/libexec/mysqld --user=mysql --datadir=/var/lib/mysql --bind-address=127.0.0.1 \
        --innodb-buffer-pool-size=256M --innodb-lock-wait-timeout=900 &
    for _ in $(seq 1 60); do mysqladmin ping >/dev/null 2>&1 && break; sleep 1; done
    mysql -e "CREATE DATABASE IF NOT EXISTS slurm_acct_db;
              CREATE USER IF NOT EXISTS 'slurm'@'localhost' IDENTIFIED BY 'fake-cluster-only';
              GRANT ALL ON slurm_acct_db.* TO 'slurm'@'localhost'; FLUSH PRIVILEGES;"
    exec gosu slurm /usr/sbin/slurmdbd -D
    ;;
ctld)
    wait_port slurmdbd 6819
    if [ ! -f /var/lib/slurm/.accounts ]; then
        /opt/slurm/bin/sacctmgr -i add cluster fake >/dev/null
        /usr/local/sbin/fake-accounts qos
    fi
    gosu slurm /usr/sbin/slurmctld -D -i &
    ctld=$!
    wait_port localhost 6817
    if [ ! -f /var/lib/slurm/.accounts ]; then
        for _ in $(seq 1 30); do
            grep -q gpu:a100 < <(/opt/slurm/bin/sacctmgr -nP show tres type=gres) && break
            sleep 1
        done
        /usr/local/sbin/fake-accounts people
        touch /var/lib/slurm/.accounts
    fi
    # the node states a cluster has on any day: one drained by the admins, one down
    for _ in $(seq 1 120); do
        if grep -qv -e '\*' -e unk < <(/opt/slurm/bin/sinfo -h -n c3 -o %t); then break; fi
        sleep 1
    done
    /opt/slurm/bin/scontrol update nodename=c3 state=drain reason="disk replaced"
    /opt/slurm/bin/scontrol update nodename=c4 state=down reason="power supply"
    touch /var/lib/slurm/.ready
    wait "$ctld"
    ;;
node)
    for i in 0 1; do [ -e "/dev/fake_gpu$i" ] || mknod -m 666 "/dev/fake_gpu$i" c 1 3; done  # gres.conf's GPUs
    /usr/sbin/sshd -f /etc/ssh/sshd_config.node
    wait_port slurmctld 6817
    exec /usr/sbin/slurmd -D -N "$(hostname -s)"
    ;;
login)
    host_key
    mkdir -p /var/lib/fakeduo
    touch /var/lib/fakeduo/pushes.log
    exec /usr/sbin/sshd -D -e -f /etc/ssh/sshd_config.login
    ;;
*)
    exec "$@"
    ;;
esac
