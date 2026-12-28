"""run.sh and the shell lines that start and cancel an ask. It runs in its own tmux session, so it outlives
the app; files the agent edits anyway are put back.

In the ask's folder ($HPCHUB_RUN) lie HPC Hub's own files: meta.json, run.sh, prompt.md, state, log, pid, cancelled,
group (who still runs of an agent that was asked to stop), then.json (how the files stood when it still ran after
that), answers.sh (answers.py, for Stop), the files as they were (before.json, snapshot/) and, once the agent ended,
answer.md, proposed/, put_back, left and notes. The agent writes in its agent/ only ($OUT: answer.md,
proposed/); guard_files/answers.py takes them from there. In an older HPC Hub's ask both were one folder: its files
have the same names, so it reads as before."""

import base64
import json
import shlex

from ...agents.ask_all import ANSWERS, NO_FSMONITOR, OWN_FOLDER, whole
from ...core import hub_dir, noted
from .model import ENDED, ROOT, UNKEPT, Ask, check_id
from .prompt import prompt

PROMPT = '"$HPCHUB_RUN/prompt.md"'  # a shell word: what the agent is asked


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _path_word(path: str) -> str:
    """The file as a shell word: ~ and ~/x expand, everything else is quoted."""
    path = path.strip()
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return f'"$HOME"/{shlex.quote(path[2:])}'
    return shlex.quote(path)


def script(a: Ask, agent_cmd: str) -> str:
    """The bash script run.sh. agent_cmd runs the agent once with the prompt in PROMPT (ask_all.headless with that
    file); it may use $OUT, the agent's own folder."""
    return whole("\n".join([
        "set -u",
        NO_FSMONITOR,
        ANSWERS,
        f'HPCHUB_RUN="$HOME"/{ROOT}/{a.id}',
        'OUT=$HPCHUB_RUN/agent',
        # where nothing new can be written in the folder, the file that is there is written over
        'state() { { printf %s "$1" > "$HPCHUB_RUN/state.tmp" && mv -f "$HPCHUB_RUN/state.tmp" "$HPCHUB_RUN/state"; } '
        '2> /dev/null || printf %s "$1" > "$HPCHUB_RUN/state"; }',
        f"FILE={_path_word(a.path)}",
        'DIR=$(dirname -- "$FILE")',
        'ROOT=$(git -C "$DIR" rev-parse --show-toplevel 2>/dev/null) || ROOT=$(cd -- "$DIR" 2>/dev/null && pwd -P)',
        'if [ -z "$ROOT" ]; then echo "Folder not found: $DIR" > "$HPCHUB_RUN/log"; state failed; exit 1; fi',
        'ABS=$(cd -- "$DIR" && pwd -P)/$(basename -- "$FILE")',
        'REL=${ABS#"$ROOT"/}',
        'export HPCHUB_RUN OUT ROOT REL',
        'printf %s "$ROOT" > "$HPCHUB_RUN/root"',
        'cd "$ROOT" || { state failed; exit 1; }',
        OWN_FOLDER,  # its agent files are yours alone: the log says why not
        'hpchub_own_folder > "$HPCHUB_RUN/log" 2>&1 || { state failed; exit 1; }',
        'mkdir "$OUT" "$OUT/proposed" 2> "$HPCHUB_RUN/log" || { state failed; exit 1; }',  # new: only this run's
        # the file as it was: the base for the proposal, and what is put back; and what git says of the others
        'hpchub_answers before "$HPCHUB_RUN" "$ROOT" "$ABS" "$REL" 2> "$HPCHUB_RUN/log" || { state failed; exit 1; }',
        f'P=$(printf %s {_b64(prompt(a))} | base64 -d)',
        r'P=${P//\$OUT/"$OUT"}; P=${P//\$ROOT/"$ROOT"}; P=${P//\$REL/"$REL"}',
        f'printf "%s\\n" "$P" > {PROMPT}',
        '[ -f "$HPCHUB_RUN/cancelled" ] && { state cancelled; exit 0; }',
        'state running',
        ': > "$HPCHUB_RUN/after.log"',
        # with what git goes by here: where its settings aren't the same, no other file is put back
        f"{{ printf 'export PATH=%q\\n' \"$PATH\"; for v in XDG_CONFIG_HOME GIT_CONFIG_GLOBAL; do "
        "[ -z \"${!v+x}\" ] || printf 'export %s=%q\\n' $v \"${!v}\"; done; "
        f"echo {shlex.quote(NO_FSMONITOR)}; declare -f hpchub_answers; }} > \"$HPCHUB_RUN/answers.sh\"",
        # its own process group, so cancel stops the agent and everything it started, and this script goes on
        noted.SH + noted.GROUP_SH + 'S=; if command -v setsid > /dev/null; then S=setsid; else set -m; fi',
        f'$S bash -c {shlex.quote(agent_cmd)} > "$HPCHUB_RUN/log" 2>&1 < /dev/null &',
        'AGENT=$!; set +m',
        # cancelled while it was being noted: cancel_command found no note to go by
        'NOTE=$(hh_note $AGENT); echo "$NOTE" > "$HPCHUB_RUN/pid"; [ ! -f "$HPCHUB_RUN/cancelled" ] || hh_end "$NOTE"',
        'wait $AGENT; rc=$?',
        # asked to stop, the first program of its group can end long before the agent, which may still write: until all
        # have ended nothing is put back, and the ask isn't over
        '[ ! -f "$HPCHUB_RUN/cancelled" ] || hh_wait "$AGENT" "$HPCHUB_RUN/group"',
        # its answer and proposals; files it changed in place anyway: the asked one, and in a git repository those
        # that were clean before (so the last commit is what they were). What can't be kept isn't put back
        'end=failed; if ! hpchub_answers after "$HPCHUB_RUN" "$OUT" 2> "$HPCHUB_RUN/after.log"; then',
        f'  rc=1; end={UNKEPT}; tail -n 1 "$HPCHUB_RUN/after.log" >> "$HPCHUB_RUN/log"',
        '  echo "HPC Hub could not keep what the agent left (is your disk full?). Files it changed may still be as it '
        'left them; its own folder is $OUT" >> "$HPCHUB_RUN/log"',
        'fi',
        '[ -s "$HPCHUB_RUN/answer.md" ] || tail -c 20000 "$HPCHUB_RUN/log" > "$HPCHUB_RUN/answer.md"',
        '[ -f "$HPCHUB_RUN/cancelled" ] && { state cancelled; exit 0; }',
        'if [ $rc = 0 ]; then state done; else state $end; fi',
    ]))


def start_command(a: Ask, tmux_line: str) -> str:
    """One shell line for the login node: make the folder (only yours), write meta.json, run.sh from stdin (it holds
    the prompt, kept off the command line), then tmux_line (which
    starts `bash run.sh` in tmux on the node)."""
    out = f'"$HOME"/{ROOT}/{a.id}'
    return (f"umask 077 && {hub_dir.PRIVATE} && mkdir -p {out} && "
            f"printf %s {_b64(json.dumps(a.meta()))} | base64 -d > {out}/meta.json && "
            f"cat > {out}/run.sh && printf starting > {out}/state && {tmux_line}")


def run_line(a: Ask) -> str:
    return f'bash "$HOME"/{ROOT}/{a.id}/run.sh'


# HPC Hub's own files of an ask are read as plain files only, and nothing is written through a link.
PLAIN = 'plain() { if [ -f "$1" ] && [ ! -L "$1" ]; then cat "$1" 2>/dev/null; fi; }; '


def _mark(out: str) -> str:
    return f"{{ [ -e {out}/cancelled ] || [ -L {out}/cancelled ] || touch {out}/cancelled; }}"


def _cancelled(out: str) -> str:
    return (f"{{ [ -d {out}/state ] || {{ new=$(mktemp {out}/state.XXXXXX) && printf cancelled > \"$new\" && "
            f"mv -f \"$new\" {out}/state; }}; }}")


def _unless_ended(out: str, then: str) -> str:
    """After PLAIN: then, where the ask in out has no end of its own: what it ended as stays."""
    return f"case $(plain {out}/state) in {'|'.join((*ENDED, UNKEPT))}) ;; *) {then} ;; esac"


def cancel_command(ask_id: str, there: bool = False) -> str:
    """Run where the ask runs (its node): mark it cancelled and stop the agent, if it is still the one its note
    names (core/noted.py). Once all it started has ended, run.sh puts back any file the agent touched and ends as
    cancelled; that is waited for a moment, and what still runs by run.sh's list is asked too. An earlier HPC
    Hub's note is a number only: number= says it when that agent couldn't be told for certain. there: this runs on
    the ask's own node for sure, so a number that nothing has there is an agent that ended."""
    name = f"{ROOT}/{check_id(ask_id)}"
    gone = '[ -n "$(hh_at "$n")" ] || hh_is=gone; [ $hh_is = gone ] || ' if there else ""
    out = f'"$HOME"/{name}'
    return (f"{noted.SH}{noted.GROUP_SH}{noted.OLD_SH}\n"
            f"[ -d {out} ] || {{ echo hh=none; exit 0; }}; {PLAIN}{_mark(out)}; "
            f"n=$(plain {out}/pid); hh_end \"$n\"; "
            f"if [ $hh_is = old ]; then {gone}hh_old \"$n\" {name} {out}/pid || echo \"number=$n\"; fi; "
            f"if [ $hh_is = none ]; then {_unless_ended(out, _cancelled(out))}; fi; "
            f"hh_k=0; while [ $hh_k -lt 15 ] && [ \"$(plain {out}/state)\" = running ]; do hh_k=$((hh_k + 1)); "
            f"case $hh_is in gone|stopped) hh_again \"$(plain {out}/group)\" || sleep 0.2 ;; *) break ;; esac; done; "
            # it still runs: what changes in the files from here on is left alone; an empty note leaves all of them
            f"if [ $hh_is = running ] && [ ! -e {out}/then.json ] && [ ! -L {out}/then.json ]; then "
            f": > {out}/then.json; [ ! -f {out}/answers.sh ] || [ -L {out}/answers.sh ] || "
            f"bash -c '. \"$1/answers.sh\"; hpchub_answers then \"$1\"' x {out} > /dev/null 2>&1; fi; "
            'echo "hh=$hh_is"')


def give_up_command(ask_id: str) -> str:
    """Mark an ask cancelled whose agent can't be looked at any more, unless it has ended. Nothing is stopped."""
    out = f'"$HOME"/{ROOT}/{check_id(ask_id)}'
    return PLAIN + _unless_ended(out, f"{_mark(out)}; {_cancelled(out)}")
