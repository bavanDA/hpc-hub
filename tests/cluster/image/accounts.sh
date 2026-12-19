#!/bin/bash
# The fake cluster's people, groups and priorities (QoS), like Wulver's: no default QoS on a group (HPC Hub must name
# one), a course group named for its term, a "noalloc" default as on NCSA Delta, and someone with no group at all.
#   jdoe    lab (debug, low, standard), biglab (debug, high_biglab, normal), an ended course group
#   asmith  lab: someone else's jobs in your group
#   kdoe    default group is a course one that runs to 2099; also lab (HPC Hub must bill lab)
#   cdoe    only an ended course group
#   mdoe    only "noalloc" (can't run jobs)
#   ndoe    no Slurm association at all
# "qos" before slurmctld starts (its queues name the QoS), "people" once it is up (a GPU type's TRES is known to
# slurmdbd only after slurmctld told it).
set -euo pipefail
S=/opt/slurm/bin/sacctmgr
add() { "$S" -i "$@" >/dev/null; }

if [ "${1:-}" = qos ]; then
    add add qos low UsageFactor=0 MaxWall=3-00:00:00 Priority=10
    add add qos standard UsageFactor=1 MaxWall=3-00:00:00 Priority=30
    add add qos debug UsageFactor=0 MaxWall=00:30:00 MaxTRES=cpu=2,mem=2G MaxTRESPU=cpu=2,mem=2G MaxJobsPU=1
    add add qos course UsageFactor=1 MaxWall=3-00:00:00 MaxTRES=cpu=2
    add add qos high_biglab UsageFactor=0 MaxWall=5-00:00:00 Priority=50
    exit 0
fi

add modify qos standard set MaxTRESPU=gres/gpu:a100=1
add modify qos course set MaxTRES=cpu=2,gres/gpu=1

add add account lab Description=lab Organization=fake
add add account biglab Description=biglab Organization=fake
add add account 2025-spring-cs-100-jdoe Description=course Organization=fake
add add account 2099-fall-cs-200-kdoe Description=course Organization=fake
add add account 2025-spring-cs-100-cdoe Description=course Organization=fake
add add account noalloc Description=noalloc Organization=fake

add add user jdoe Account=lab DefaultAccount=lab QOS=debug,low,standard
add add user jdoe Account=biglab QOS=debug,high_biglab,normal
add add user jdoe Account=2025-spring-cs-100-jdoe QOS=course
add add user asmith Account=lab DefaultAccount=lab QOS=debug,low,standard
add add user kdoe Account=2099-fall-cs-200-kdoe DefaultAccount=2099-fall-cs-200-kdoe QOS=course
add add user kdoe Account=lab QOS=debug,low,standard
add add user cdoe Account=2025-spring-cs-100-cdoe DefaultAccount=2025-spring-cs-100-cdoe QOS=course
add add user mdoe Account=noalloc DefaultAccount=noalloc QOS=normal
# noalloc's jobs are refused, as on Delta ("Jobs cannot be submitted using the noalloc account")
add modify account noalloc set MaxSubmitJobs=0
