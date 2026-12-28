"""Decide what a login prompt (from ssh or openconnect) is asking for."""

import re

from ..core.text import t

USERNAME = "username"
PASSWORD = "password"
DUO = "duo"
CODE = "code"  # a one-time code from an authenticator app (TOTP), e.g. SDSC Expanse
GROUP = "group"
PASSPHRASE = "passphrase"
CHANGE = "change"  # an expired password to change (PAM: "Current password:", "New password:"), after the right one
UNKNOWN = "unknown"

# "Password2:": ocserv's field for a RADIUS challenge (Duo's menu as the form's message), a second factor too
_DUO = re.compile(r"duo|passcode|second password|secondary password|push|password ?[2-9]\b", re.I)
# PAM's questions when the password has expired: "(current) UNIX password:", "Current password:", "New password:",
# "Retype new password:", "Old Password:". They come after the right password, so they never mean a wrong one.
_CHANGE = re.compile(r"\b(current|old|new|retype|re-enter|reenter|confirm)\b", re.I)  # with "password" before a colon
_PASSWORD = re.compile("password", re.I)
_CODE = re.compile(r"totp|verification code|one[- ]time|\botp\b|authenticator|token code", re.I)


def _asks_for_a_new_one(p: str) -> bool:
    """Is there one of those words, and "password" after it before the next colon? The first word of each part tells."""
    return any((m := _CHANGE.search(part)) and _PASSWORD.search(part, m.end()) for part in p.split(":"))


def classify(prompt: str) -> str:
    p = prompt.strip().lower()
    if "passphrase" in p:
        return PASSPHRASE
    if _CODE.search(p):
        return CODE
    if _DUO.search(p):
        return DUO
    if _asks_for_a_new_one(re.sub(r"(?<!\S)\S*@\S*", "", p)):  # not the user's name in "(new@host) Password:"
        return CHANGE
    if "password" in p:
        return PASSWORD
    if re.search(r"user ?name|login:", p):
        return USERNAME
    if re.search(r"\bgroup\b", p):
        return GROUP
    return UNKNOWN


# Duo's own menu, as pam_duo and a RADIUS challenge show it: " 1. Duo Push to ...", "Passcode or option (1-3):".
# Only this makes a password field after it Duo's question: a notice that names Duo or a passcode doesn't.
_DUO_MENU = re.compile(r"^[^\S\n]*\d+\.\s*(duo push|phone call|sms passcodes?)\b|passcode or option\b", re.I | re.M)


def duo_menu(text: str) -> bool:
    """Is text (a form's message, a question) Duo's menu of ways to answer?"""
    return bool(_DUO_MENU.search(text))


def group_choice(prompt: str, wanted: str) -> str:
    """Answer an openconnect 'GROUP: [a|b]:' prompt."""
    m = re.search(r"\[([^\]]*)\]", prompt[:prompt.rfind("]") + 1])  # after the last ] none can match: read once
    options = [o.strip() for o in m.group(1).split("|")] if m else []
    if wanted and (not options or wanted in options):
        return wanted
    return options[0] if options else wanted


def duo_reply(prompt: str, answer: str) -> str:
    """Turn 'push'/'phone' into the menu number when Duo lists numbered options."""
    want = answer.strip().lower()
    kind = "push" if want.startswith("push") else "phone" if want.startswith("phone") else ""
    if not kind:
        return answer
    nth = int(want[len(kind):] or 1)
    label = r"duo push" if kind == "push" else r"phone call"
    found = re.findall(rf"^[^\S\n]*(\d+)\.\s*{label}", prompt, re.I | re.M)
    return found[nth - 1] if len(found) >= nth else answer


# -- Duo: how you answer it (Settings, Duo method) ---------------------------------------------------------

DUO_METHODS = ("push", "phone", "sms", "passcode")
SEND, ASK, STOP = "send", "ask", "stop"
ASK_DUO_CODE = t("backend.duo.askPasscode")
ASK_SMS = t("backend.duo.askSms")
TEXTED = "texted"  # a VPN without a menu fails on "sms" and texts the codes: the second sign-in asks for one


def duo_method(answer: str) -> str:
    """push, phone, sms or passcode, from the saved answer ("push2" is the second phone's push; a typed number,
    once allowed as the answer itself, is a passcode)."""
    a = answer.strip().lower()
    for m in DUO_METHODS:
        if a.startswith(m):
            return m
    return "passcode" if a.isdigit() else "push"


def _sms_option(prompt: str) -> str:
    m = re.search(r"^[^\S\n]*(\d+)\.\s*SMS passcodes", prompt, re.I | re.M)
    return m.group(1) if m else ""


def duo_action(prompt: str, answer: str, times: int) -> tuple[str, str]:
    """What to do the n-th time (from 1) Duo asks: (SEND, text), (ASK, what to tell you), or (STOP, why). Duo asks a
    second time only after "send me texts"; any other second time means the first answer failed, and asking again
    would lock the account."""
    if answer == TEXTED:  # the VPN's second sign-in, after it texted the codes
        return (ASK, ASK_SMS) if times == 1 else (STOP, "Duo didn't accept the passcode")
    method = duo_method(answer)
    if method == "passcode":
        return (ASK, ASK_DUO_CODE) if times == 1 else (STOP, "Duo didn't accept the passcode")
    if method == "sms":
        if times == 1:
            option = _sms_option(prompt)
            return (SEND, option) if option else (SEND, "sms")
        if times == 2:
            return (ASK, ASK_SMS)
        return (STOP, "Duo didn't accept the passcode")
    if times > 1:
        return (STOP, f"Duo asked again after the {'call' if method == 'phone' else 'push'}")
    return (SEND, duo_reply(prompt, answer if answer.strip() else "push"))
