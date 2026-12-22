"""Which agent a tab's Chat view talks to, told by the tab's tmux name: hpchub-claude-..., hpchub-codex-..., and so on.
The chat.* methods (api/methods/chat.py) ask agent(session) and call its module, so every agent's chat reaches the app
in one shape: the one Claude's has (chat_view.py), which app/src/components/chat/model.ts draws.

How to add an agent (Cursor, Antigravity, ...):
1. Write agents/chat_<agent>.py (chat_codex.py is a whole example) with these, the shapes chat_view.py gives:
   read(ssh, session, file="", offset=-1, since=0) -> dict
       {waiting: true} until the agent has written its chat ({waiting, unknown} for a tab it can't follow), else
       {file, offset, size, trimmed, reset, cwd, events, links}. file and offset come back on the next read: read
       on from there, a bounded piece (READ_MAX) at a time, the first read only the end of a long chat. events:
       {kind: user | text | command | note, id, text}, {kind: tool, id, name, input}, {kind: result, id, tool, text,
       error}; ids stay the same when a line is read again. Tool names model.ts describe() knows: Bash {command},
       Read {file_path}, Write {file_path, content}, Edit {file_path, old_string, new_string}, Patch {file_path,
       change: add | update | delete, diff (unified hunks) or content}, Grep, Glob, WebFetch {url}, WebSearch
       {query}, TodoWrite {todos}, Thinking {text}; any other shows with its name. links: [] unless the agent's
       lines say which came before which (Claude's do).
   screen(ssh, session, node="") -> dict
       {busy, background, mode, ask, ready, box, draft, at} from the pane (gone: true once the session ended, ended:
       true once the agent left only its shell: chat_view.over). box: its own input box, seen in a form you know, and
       no question; at: {box, foot, busy}, the rows that must still show when keys are typed there. ask:
       {question, detail, options: [{key, label}], permission}; options [] when only the terminal can answer it.
   send_command(session, text, draft="", node="") -> str and key_command(session, key, node="") -> str
       the shell lines that type your message (emptying draft first) and press an answer's key.
   clear_command(session, draft, node="") -> str: the shell line that empties its input box, sending nothing.
   NAME: what the app calls it ("ChatGPT"), MODES: whether chat.mode may press Shift+Tab (Claude's modes).
   ON_NODE: read() takes node= too, and reads on the node the tab runs on (chat_agy.py: SQLite in WAL mode).
2. Add it to AGENTS below, by its tab's prefix.
3. Add it to CHAT_AGENTS in app/src/components/chat/agents.ts, so its tabs show Chat | Terminal."""

from dataclasses import dataclass
from types import ModuleType

from . import chat_agy, chat_codex, chat_cursor, chat_view


@dataclass(frozen=True)
class ChatAgent:
    prefix: str  # the start of its tabs' tmux names
    name: str  # what the app and its messages call it
    module: ModuleType  # read, screen, send_command, clear_command, key_command (looked up when called)
    modes: bool = False  # Claude's permission modes, switched with Shift+Tab (chat.mode)
    on_node: bool = False  # its read() takes node= and reads there


AGENTS = (
    ChatAgent("hpchub-claude-", "Claude", chat_view, modes=True),
    ChatAgent("hpchub-codex-", chat_codex.NAME, chat_codex, modes=chat_codex.MODES),
    ChatAgent("hpchub-cursor-", chat_cursor.NAME, chat_cursor, modes=chat_cursor.MODES),
    ChatAgent("hpchub-agy-", chat_agy.NAME, chat_agy, modes=chat_agy.MODES, on_node=chat_agy.ON_NODE),
)


def agent(session: str) -> ChatAgent:
    """The agent of a tab; Claude's reader for any other (it answers {waiting, unknown}, as it always has)."""
    return next((a for a in AGENTS if session.startswith(a.prefix)), AGENTS[0])
