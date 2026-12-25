"""The questions of a sign-in, asked in the terminal. What may be a secret is typed without being shown."""

import getpass
import sys
import warnings

from ..core.text import t


class NoTerminal(Exception):
    """Nobody can type here."""


def plain(text: str) -> str:
    """text from a cluster or a VPN server without what steers a terminal (colours, a changed title, hidden letters)."""
    return "".join(c if c == "\n" or c.isprintable() else " " for c in str(text))


def show(text: str) -> None:
    print(plain(text), file=sys.stderr, flush=True)


def there() -> bool:
    return sys.stdin.isatty() and sys.stderr.isatty()


def hidden(prompt: str) -> str:
    """Read without showing it, or not at all: getpass alone would go on with it shown."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(plain(prompt).rstrip(": ") + ": ", stream=sys.stderr)
        except getpass.GetPassWarning as e:
            raise NoTerminal(t("backend.engine.noTerminal")) from e


def seen(prompt: str) -> str:
    print(plain(prompt), end=" ", file=sys.stderr, flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.strip()


def ask(question: dict) -> str | None:
    """The answer to a question of the engine. None: none given, which stops the sign-in."""
    if not there():
        raise NoTerminal(t("backend.engine.noTerminal"))
    kind = question.get("kind")
    try:
        if kind == "username":
            return seen(t("backend.engine.askUser", label=question["label"], name=question["name"])) or None
        if kind == "confirm":
            show(f"{question.get('title', '')}\n{question.get('prompt', '')}")
            return "yes" if seen(t("backend.engine.askYes")).lower() in ("y", "yes") else None
        if kind == "web-login":
            if question.get("why"):
                show(question["why"])
            show(t("backend.engine.webSteps", name=question["name"], url=question["url"], site=question["site"],
                   last=question["last"], cookie=question["cookie"]))
            return hidden(t("backend.engine.askToken", cookie=question["cookie"])) or None
        if kind == "code":
            if question.get("note"):
                show(question["note"])
            return hidden(t("backend.engine.askCode")) or None
        if kind == "ask":
            return hidden(question.get("prompt", "")) or None
    except EOFError:  # quiet: Ctrl+D is "no answer"
        print(file=sys.stderr)
    return None
