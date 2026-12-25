"""Every command in the suggested Claude allow list, checked against a table of what each one can write. Runs with
nobody watching use the list, so a suggested command must not be able to write a file it is told to (with chosen
content), change jobs, or run another program. The table comes from each program's manual (GNU coreutils, procps,
util-linux, Slurm 23/24); a command added to the suggestion has to be added here first, with what it can write."""

from hpc_hub.agents import permissions as perms

# Suggested commands and why they write nothing chosen by their arguments (only stdout, or the app's own state).
READS_ONLY = {
    "grep": "no output-file option", "head": "stdout only", "tail": "stdout only", "cat": "stdout only",
    "ls": "stdout only", "cd": "shell builtin", "pwd": "stdout only",
    "echo": "stdout only (a > redirect is Claude's own check: it asks)", "printf": "stdout only (-v sets a variable)",
    "cut": "stdout only", "wc": "--files0-from reads", "nl": "stdout only", "tr": "stdout only",
    "diff": "stdout only", "cmp": "stdout only", "comm": "stdout only", "paste": "stdout only",
    "column": "stdout only", "tac": "stdout only", "which": "stdout only", "type": "shell builtin",
    "stat": "stdout only", "du": "--files0-from reads", "df": "--output picks columns, not a file",
    "realpath": "stdout only", "readlink": "stdout only", "basename": "stdout only", "dirname": "stdout only",
    "date": "-f reads; -s needs root", "seq": "stdout only", "sleep": "nothing", "true": "nothing",
    "test": "nothing", "hostname": "-F reads; setting it needs root", "nproc": "stdout only",
    "lscpu": "stdout only", "free": "stdout only", "ps": "stdout only", "pgrep": "stdout only",
    "md5sum": "-c reads", "sha256sum": "-c reads", "strings": "-o is the offset radix", "od": "stdout only",
    "jq": "stdout only (--rawfile and --slurpfile read)", "zcat": "stdout only",
    "mkdir": "makes an empty folder, no content", "touch": "makes an empty file or sets times, no content",
    "squeue": "stdout only", "sacct": "stdout only", "sinfo": "stdout only", "sreport": "stdout only",
    "sstat": "stdout only", "seff": "stdout only", "sshare": "stdout only", "sprio": "stdout only",
    "quota": "stdout only", "hpchub-size": "writes only its own job history (~/.hpc-hub), never a path it is given",
}

# Commands that can write a file they are told to, change jobs, or run programs: never in the suggestion.
WRITES = {
    "xxd": "-r writes the bytes it decodes to its second file argument",
    "tree": "-o FILE",
    "uniq": "a second file argument is the output file",
    "sort": "-o FILE; --compress-program runs a program",
    "split": "writes pieces named by its prefix argument", "csplit": "as split", "shuf": "-o FILE",
    "tee": "writes every file argument", "cp": "copies to any path", "mv": "moves to any path",
    "ln": "links at any path", "install": "copies to any path", "dd": "of=FILE", "truncate": "resizes any file",
    "file": "-C writes a compiled magic file",
    "sacctmgr": "dump ... file=FILE; add, modify and delete change the accounts",
    "scontrol": "write batch_script JOB FILE; update, hold, requeue and release change jobs",
    "tar": "-f FILE and --to-command", "gzip": "writes FILE.gz beside any file", "zip": "writes the archive",
    "patch": "-o FILE and patched files", "sed": "-i and the w command", "awk": "print > FILE and system()",
    "find": "-fprint FILE and -exec", "rsync": "copies to any path", "curl": "-o FILE", "wget": "-O FILE",
    "git": "diff --output, pull --upload-pack and config", "less": "s saves to a file, ! runs a shell",
}


def test_every_suggested_command_has_been_checked():
    unchecked = perms.SUGGESTED - set(READS_ONLY)
    assert not unchecked, f"add these to READS_ONLY with what they can write first: {sorted(unchecked)}"


def test_no_suggested_command_writes_a_file_it_is_told_to():
    writers = perms.SUGGESTED & set(WRITES)
    assert not writers, {c: WRITES[c] for c in sorted(writers)}


def test_the_two_tables_dont_overlap():
    assert not set(READS_ONLY) & set(WRITES)
