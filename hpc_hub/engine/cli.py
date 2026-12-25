"""hpc-hub-engine: the commands a person or an agent types on the server."""

import json
import re
import shlex
import sys
import textwrap
from collections import deque

from ..core.paths import log_dir
from ..core.quickfix import app_version
from ..core.text import t
from . import client, place, terminal

OK, FAILED, USAGE, NOT_CONNECTED = 0, 1, 2, 3
NO_LOGIN = 255  # run: the command never ran, or its connection broke, as with ssh
STOPPED = 130  # Ctrl+C
TIMEOUT = 600  # seconds run waits for a command
CLUSTER = re.compile(r"[a-z0-9][a-z0-9-]*")  # an id is part of its log file's name
COMMANDS = {"connect": 1, "status": (0, 1), "run": 2, "disconnect": 1, "forget": 1, "log": (0, 1), "stop": 0,
            "serve": 0}
VALUED = {"connect": {"--user", "--duo"}, "run": {"--timeout"}, "log": {"-n"}}
FLAGS = {"connect": {"--remember"}, "status": {"--json"}}
HELP = (("connect CLUSTER [--user NAME] [--duo push|phone|sms|passcode] [--remember]", "helpConnect"),
        ("run CLUSTER [--timeout SECONDS] 'COMMAND LINE'", "helpRun"),
        ("run CLUSTER [--timeout SECONDS] -- COMMAND ARGUMENT...", "helpRunWords"),
        ("status [CLUSTER] [--json]", "helpStatus"), ("log [CLUSTER] [-n LINES]", "helpLog"),
        ("disconnect CLUSTER", "helpDisconnect"), ("forget CLUSTER", "helpForget"), ("stop", "helpStop"))


class Usage(Exception):
    pass


def parse(argv: list[str]) -> tuple[str, dict[str, str | bool], list[str]]:
    """(command, options, the rest). For run the rest is the cluster and then the command's own words, untouched:
    its options are the command's, not ours."""
    name, *left = argv
    if name not in COMMANDS:
        raise Usage(t("backend.engine.noSuch", word=name))
    options, words = {}, []
    while left:
        word = left.pop(0)
        if name == "run" and words and (word == "--" or not word.startswith("-")):
            words += left if word == "--" else [word, *left]
            break
        option, _, value = word.partition("=")
        if word in FLAGS.get(name, ()):
            options[word] = True
        elif option in VALUED.get(name, ()):
            if "=" not in word and not left:
                raise Usage(t("backend.engine.needsValue", word=option))
            options[option] = value if "=" in word else left.pop(0)
        elif word.startswith("-"):
            raise Usage(t("backend.engine.noSuch", word=word))
        else:
            words.append(word)
    counts = COMMANDS[name]
    if name == "run":
        fits = len(words) >= 2
    else:
        fits = len(words) in (counts if isinstance(counts, tuple) else (counts,))
    if not fits:
        raise Usage(t("backend.engine.wrongWords", word=name))
    if words and not CLUSTER.fullmatch(words[0]):
        raise Usage(t("backend.engine.noSuch", word=words[0]))
    return name, options, words


def usage() -> str:
    lines = [t("backend.engine.usage")]
    for words, key in HELP:
        what = textwrap.fill(t(f"backend.engine.{key}"), 90, initial_indent=" " * 6, subsequent_indent=" " * 6)
        lines += ["", f"  hpc-hub-engine {words}", what]
    return "\n".join(lines)


def number(options: dict, option: str, usual: int) -> int:
    value = options.get(option, usual)
    if isinstance(value, str) and not (value.isascii() and value.isdigit()):
        raise Usage(t("backend.engine.notNumber", word=option))
    return int(value)


# -- the commands --------------------------------------------------------------------------------------------
def connect(options: dict, words: list[str]) -> int:
    if not terminal.there():  # an agent can't sign in, and must not wait for someone who isn't there
        raise terminal.NoTerminal(t("backend.engine.noTerminal"))
    client.start()
    last = ""

    def say(step: dict) -> None:
        nonlocal last
        line = step["detail"] or step["state"]
        if line != last:
            last = line
            terminal.show(line)
    got = client.call("connect", {"cluster": words[0], "user": options.get("--user", ""),
                                  "duo": options.get("--duo", ""), "remember": "--remember" in options},
                      say, terminal.ask)
    print(t("backend.engine.already" if got["already"] else "backend.engine.connected", name=got["name"]))
    print(t("backend.engine.lingerOff") if place.ends_at_logout() else t("backend.engine.closeIt"))
    return OK


def status(options: dict, words: list[str]) -> int:
    try:
        got = client.call("status")
    except client.NotRunning:
        got = {"engine": {"running": False}, "clusters": []}
    if words and got["engine"]["running"]:
        got["clusters"] = [c for c in got["clusters"] if c["id"] == words[0]]
        if not got["clusters"]:
            raise client.EngineError(t("backend.engine.noSuch", word=words[0]))
    if "--json" in options:
        print(json.dumps(got, indent=2))
    elif not got["engine"]["running"]:
        print(t("backend.engine.notRunning"))
    else:
        for c in got["clusters"]:
            why = " ".join(x for x in (c["detail"], c["lost_why"]) if x)
            print(terminal.plain(f"{c['id']:<12} {c['state']}{': ' + why if why else ''}"))
    return OK if not words or any(c["connected"] for c in got["clusters"]) else NOT_CONNECTED


def run(options: dict, words: list[str]) -> int:
    cluster, *command = words
    timeout = number(options, "--timeout", TIMEOUT)
    try:
        # one word is a line for the cluster's shell; more are one command, each word kept as it was typed
        got = client.call("run", {"cluster": cluster, "timeout": timeout,
                                  "command": command[0] if len(command) == 1 else shlex.join(command)})
    except client.EngineError as e:
        terminal.show(str(e))
        return NO_LOGIN
    for stream, text in ((sys.stdout, got["stdout"]), (sys.stderr, got["stderr"])):
        stream.reconfigure(errors="replace")  # a server whose language setting has fewer letters
        stream.write(text)
        stream.flush()
    if got["late"]:
        terminal.show(t("backend.engine.late", seconds=timeout))
    return got["exit"]


def disconnect(_options: dict, words: list[str]) -> int:
    got = client.call("disconnect", {"cluster": words[0]})
    print(t("backend.engine.disconnected", name=got["name"]))
    return OK


def forget(_options: dict, words: list[str]) -> int:
    client.start()
    print(t("backend.engine.forgotten", name=client.call("forget", {"cluster": words[0]})["name"]))
    return OK


def log(options: dict, words: list[str]) -> int:
    """From the file, so it is there when the engine isn't."""
    path = log_dir() / f"{words[0] if words else 'hpc-hub'}.log"
    count = number(options, "-n", 100)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = deque(f, maxlen=count)
    except FileNotFoundError:
        terminal.show(t("backend.engine.noLog", path=str(path)))
        return FAILED
    for line in lines:
        print(terminal.plain(line.rstrip("\n")))
    return OK


def stop(_options: dict, _words: list[str]) -> int:
    try:
        client.stop()
    except client.NotRunning:
        print(t("backend.engine.notRunning"))
        return OK
    print(t("backend.engine.stopped"))
    return OK


def serve(_options: dict, _words: list[str]) -> int:
    from . import serve as engine
    return engine.main()


DO = {"connect": connect, "status": status, "run": run, "disconnect": disconnect, "forget": forget, "log": log,
      "stop": stop, "serve": serve}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not sys.platform.startswith("linux"):
        print(t("backend.engine.linuxOnly"), file=sys.stderr)
        return FAILED
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(usage())
        return OK if argv else USAGE
    if argv[0] == "--version":
        print(f"hpc-hub-engine {app_version()}")
        return OK
    try:
        name, options, words = parse(argv)
        place.settle()
        return DO[name](options, words)
    except Usage as e:
        terminal.show(f"{e}\n{t('backend.engine.seeHelp')}")
        return USAGE
    except (client.EngineError, terminal.NoTerminal, RuntimeError, OSError) as e:
        terminal.show(str(e))
        return FAILED
    except KeyboardInterrupt:  # during a sign-in the engine sees this command go, and stops it
        terminal.show("")
        return STOPPED
