"""bash 5.2.21 (Ubuntu 24.04) breaks when a signal with a trap comes while it reads $(...) or <(...): the trap isn't
run, so that Stop is lost, or the script ends there. It takes the right moment, so no run shows it for sure.
`...` is read in another way and has no such fault, nor has a script whose only trap is for EXIT. So a script that a
person can stop reads no $(...) from its trap on, and each script with a trap for a signal is named here."""

import ast
import re
from pathlib import Path

import pytest

from hpc_hub.agents import ask_all
from hpc_hub.agents.catalog import CLAUDE
from hpc_hub.api.methods import files_copy
from hpc_hub.backup import copy, scan
from hpc_hub.backup.policy import Purge
from hpc_hub.core.config import AgentSettings, ComputeProfile
from hpc_hub.files import transfer

PKG = Path(__file__).resolve().parent.parent / "hpc_hub"
SIGNALS = r"\b(?:HUP|INT|QUIT|TERM|USR1|USR2)\b"
# not trap '' (the signal is ignored) and not trap - (as it was before)
TRAP = re.compile(rf"(?<![^\s;{{(&|])trap (?!''|\"\"|-)[^\n]*?{SIGNALS}")
CLAUDE_ON = AgentSettings(command="claude")
ID = "20261101-120000-a1b2"

# file: its scripts, and the functions that may still read $(...)
READS_NONE = {
    # these run in a `...` of their own, which has no trap, or once the signals are off (finish)
    "files/transfer.py": ([transfer.FOLDER_SH, transfer.RECEIVE_SH], {"access_of", "passes_on", "over"}),
    "files/place.py": ([files_copy.REPLACE_ONE_SH, files_copy.NEW_FILE_SH], {"access_of", "passes_on", "over"}),
    # the time limit (go on in a new job) and a cancel
    "backup/copy.py": ([copy.script("copy", ID, "/scratch/jdoe", "/project/jdoe/from-scratch",
                                    "/home/jdoe/from-scratch", "h", ComputeProfile(), total_bytes=n)
                        for n in (1, copy.CHECKSUM_UP_TO + 1)], set()),
    "backup/scan.py": ([scan.script(ID, "/scratch/jdoe", Purge(60, "atime"), 14, ComputeProfile(),
                                    agent_cmd="x")], set()),  # the agent's line runs in a ( ) of its own: ask_all.py
    "agents/ask_all.py": ([ask_all.headless(CLAUDE, CLAUDE_ON, '"$OUT/p"'),
                           ask_all.headless(CLAUDE, CLAUDE_ON, '"$OUT/p"', tools="Bash(squeue:*)")], set()),
}
# What a lost signal does in these: nothing is lost, and nothing goes on for long
MAY_READ = {
    "files/remote_fs.py": "the save is finished, whole and checked; once it replaces the file, signals are off anyway",
    "core/ssh_keys.py": "the keys file is finished, whole and read back; it takes a moment",
    "core/people_scripts.py": "Ctrl+C ends the search through their files too, and a search that was cut off removes "
                              "nobody; a run that ends there shows as Locked, and Unlock opens the account",
    "latex/box.py": "remote.stop_script asks, looks what is left, and ends that after 10 seconds",
    "latex/built.py": "remote.stop_script, as for box.py",
}


def _texts(file: Path):
    """The file's own texts: the strings of Python (what is put in an f-string as X), all of a shell script."""
    text = file.read_text(encoding="utf-8")
    if file.suffix != ".py":
        yield text
        return
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.JoinedStr):
            yield "".join(v.value if isinstance(v, ast.Constant) else "X" for v in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def _scripts():
    for file in sorted(PKG.rglob("*")):
        if file.is_file() and "__pycache__" not in file.parts and (
                file.suffix in (".py", ".sh", ".bash") or not file.suffix and file.read_bytes()[:2] == b"#!"):
            yield file


@pytest.mark.source_scan
def test_each_script_with_a_trap_for_a_signal_is_looked_at_here():
    """A new one: put it in READS_NONE, or in MAY_READ with what a lost Stop does there."""
    traps = {f.relative_to(PKG).as_posix() for f in _scripts() if any(TRAP.search(t) for t in _texts(f))}
    assert traps == (READS_NONE.keys() | MAY_READ.keys()) - {"files/place.py"}  # its trap is in transfer.py's words


def reads(script: str) -> set[str]:
    """Where script reads $(...) or <(...) while a signal has a trap: the functions' names, or the line itself."""
    trap = TRAP.search(script)
    assert trap
    found, name = {}, ""
    for part, text in (("before", script[:trap.start()]), ("after", script[trap.start():])):
        for line in text.split("\n"):
            line = re.sub(r"(^|\s)#.*", "", line)
            if start := re.match(r"(\w+)\(\) \{", line):
                name = start[1]
            if re.search(r"\$\((?!\()|<\(", line) and (name or part == "after"):
                found[name or line] = part
            if line == "}" or start and line.rstrip().endswith("}"):
                name = ""
    # a function from before the trap counts when something after it calls it
    after = script[trap.start():]
    return {n for n, part in found.items() if part == "after" or re.search(rf"\b{n}\b", after)}


@pytest.mark.parametrize("script, but", [pytest.param(s, but, id=f"{f} {i}") for f, (scripts, but) in
                                         READS_NONE.items() for i, s in enumerate(scripts)])
def test_while_a_signal_has_a_trap_the_script_itself_reads_no_dollar_bracket(script, but):
    # hh_: core/noted.py's, in a `...` of their own too
    assert {n for n in reads(script) if not n.startswith("hh_")} <= but


def test_it_sees_each_way_to_read_one():
    head = "f() { x=$(date); }\ng() {\n  y=`date`\n}\nh() { z=$(date); }\ntrap 'exit 1' HUP TERM\n"
    assert reads(head + "g; n=$((1 + 1)) # $(date)") == set()
    assert reads(head + "f") == {"f"}
    assert reads(head + 'echo "$(date)"') == {'echo "$(date)"'}
    assert reads(head + "read -r x < <(date)") == {"read -r x < <(date)"}
    for none in ("trap 'exit' EXIT", "trap '' TERM", "trap - INT"):
        assert not TRAP.search(none)
