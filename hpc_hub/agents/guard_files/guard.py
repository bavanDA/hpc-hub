#!/usr/bin/env python3
"""Claude Code hook from HPC Hub: rm goes to trash instead, and some commands always ask first.
What is on is in guard.json next to this file (HPC Hub's Permissions page writes it)."""
import json
import os
import re
import sys

event = json.load(sys.stdin)
tool = event.get("tool_input") if isinstance(event, dict) else None
cmd = tool.get("command") if isinstance(tool, dict) else ""
cmd = cmd if isinstance(cmd, str) else ""
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard.json")) as f:
        on = json.load(f)
except (OSError, ValueError):  # quiet: no guard.json: the safe defaults below
    on = None
if not isinstance(on, dict):  # none, or not an object (a hand edit): the safe defaults (trash on, asks on)
    on = {"trash": True, "ask": ["scancel", "force_push", "discard"]}
asks = on.get("ask", [])
asks = [asks] if isinstance(asks, str) else asks if isinstance(asks, list) else []  # one ask is that ask
START = (r"(?:^|[;&|(`{]|\$\(|\b(?:xargs|sudo|exec|env|nohup|command|nice)(?:\s+-\S+)*\s+|\btimeout\s+\S+\s+"
         r"|-exec(?:dir)?\s+)\s*(?:\w+=\S*\s+)*")
ASK = {
    "scancel": (START + r"scancel\b", "scancel stops jobs; the user approves each one."),
    "force_push": (r"\bgit\b[^;&|]*\bpush\b[^;&|]*(\s-f\b|--force\b|--force-with-lease|\s\+\S)",
                   "force push rewrites history on the remote; the user approves it."),
    "discard": (r"\bgit\b[^;&|]*\b(reset\b[^;&|]*--hard|clean\b[^;&|]*\s-\w*f)",
                "this throws away uncommitted work; the user approves it."),
}


def answer(decision, reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                             "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}))
    sys.exit(0)


if on.get("trash", True) is not False and (re.search(START + r"(?:/usr)?(?:/bin/)?rm\s", cmd + " ")
                        or re.search(r"\bfind\b.*\s-delete\b", cmd)):
    answer("deny", "rm is turned off here. Use `trash <paths>` instead (same flags as rm, can be undone for 7 days).")
for key in asks:
    if isinstance(key, str) and key in ASK and re.search(ASK[key][0], cmd):
        answer("ask", ASK[key][1])
sys.exit(0)
