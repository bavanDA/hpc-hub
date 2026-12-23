"""A prompt names the agent's own folder as it is, with no quotes around it: in every bash here, also a Mac's 3.2."""

import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import hpc_hub
from hpc_hub.agents import ask_all
from hpc_hub.agents.catalog import CLAUDE
from hpc_hub.backup import scan
from hpc_hub.backup.agent import PROMPT
from hpc_hub.backup.model import Purge
from hpc_hub.core.config import AgentSettings, ComputeProfile
from tests.helpers import on_linux_cluster

BASHES = sorted({b for b in (shutil.which("bash"), "/bin/bash") if b and Path(b).exists()})


def lines(script: str, first: str, last: str) -> str:
    """The lines of script from the one that begins with first to the one that ends with last."""
    found = re.search(rf"^ *{re.escape(first)}.*?{re.escape(last)}$", script, re.S | re.M)
    assert found, script
    return found[0]


@on_linux_cluster
@pytest.mark.parametrize("bash", BASHES)
def test_the_folder_is_in_the_prompt_as_it_is(tmp_path, bash):
    out = tmp_path / "it's a & b" / "claude"
    out.mkdir(parents=True)

    def run(script, **env):
        res = subprocess.run([bash, "-uc", script], capture_output=True, text=True, timeout=30,
                             env={"PATH": "/usr/bin:/bin", "OUT": str(out), "DIR": str(tmp_path), **env})
        assert (res.returncode, res.stderr) == (0, "")
    ask = ask_all.Ask("/p", "/o", "Is it 'so'?", [(CLAUDE, AgentSettings(command="claude"))])
    told = ask_all.round1_prompt(ask, CLAUDE)
    run("set -- claude " + ask_all._b64(told) + "\n" + lines(
        ask_all.script(ask), 'P=$(printf %s "$2"', '> "$HPCHUB_RUN/$1.prompt"'), HPCHUB_RUN=str(tmp_path))
    assert (tmp_path / "claude.prompt").read_text() == told.replace(ask_all.HERE, str(out))
    assert f"Markdown to {out}/answer.md" in (tmp_path / "claude.prompt").read_text()

    job = scan.script("20261101-120000-abcd", "/scratch/jdoe", Purge(60, "atime"), 14, ComputeProfile(), agent_cmd="x")
    run(lines(job, "P=$(printf %s", '> "$DIR/prompt.md"'))
    assert "$OUT" in PROMPT and (tmp_path / "prompt.md").read_text().strip() == PROMPT.replace("$OUT", str(out)).strip()


SWAP = re.compile(r'''\$\{+\w+(?:\[[^]]*\])?//?(?:\\.|\{(?:\w+\})?|[^{}/"\\])*/[^}"]*"''')


def quoted_twice(line: str) -> bool:
    """Whether line has a "${x//a/"$b"}": a quoted value put into a text that is in quotes itself. The quotes may be
    written \\" (in a Python string)."""
    plain = line.replace('\\"', " ")
    escaped = line.replace('"', " ").replace("\\ ", '"')
    return any(text[:m.start()].count('"') % 2 for text in (plain, escaped) for m in SWAP.finditer(text))


@pytest.mark.parametrize("line, twice", [
    (r'echo "${P//\$OUT/"$OUT"}"', True), (r'P=${P//\$OUT/"$OUT"}', False),
    (r'echo "${P//\/a\}/"$OUT"}"', True),
    ('echo "to ${P//a/"$b"}"', True), ('echo "a" to ${P//a/"$b"}', False),
    ('echo "${P//a/in "$b"}"', True), ('P=${P//a/in "$b"}', False),
    ('echo "${A[@]//a/"$b"}" "${A[0]/a/"$b"}"', True), ('A=("${A[@]//a/$b}" ${A[0]//a/"$b"})', False),
    (r"""f'  printf "%s\\n" "${{P//{HERE}/"$OUT"}}" > "$F"',""", True), (r"""f'  P=${{P//{HERE}/"$OUT"}}',""", False),
    (r'"echo \"${P//a/\"$b\"}\"",', True), (r'"P=${P//a/\"$b\"}",', False),
    ('echo "${P//a/$b}" "${P#"$b"}"', False)])
def test_a_value_in_quotes_inside_quotes_is_seen(line, twice):
    assert quoted_twice(line) is twice


@pytest.mark.parametrize("many", [r"\!", "{a", "{a}", "{", "/", "[", '"${a/', "a"])
def test_a_long_line_is_looked_through_at_once(many):
    began = time.monotonic()
    assert not quoted_twice('"${a/' + many * 5000)
    assert time.monotonic() - began < 5


@pytest.mark.source_scan
def test_no_quoted_text_is_put_in_inside_quotes():
    """bash 3.2 keeps the inner quotes of "${x//a/"$b"}": such a line is x=${x//a/"$b"} first."""
    top = Path(hpc_hub.__file__).parent
    files = [p for p in sorted(top.rglob("*")) if p.is_file() and p.suffix in (".py", ".sh", "")
             and "__pycache__" not in p.parts]
    lines = [(p, line) for p in files for line in p.read_text(encoding="utf-8", errors="replace").splitlines()]
    assert any(SWAP.search(line) for _, line in lines)
    assert not [f"{p.relative_to(top)}: {line.strip()}" for p, line in lines if quoted_twice(line)]
