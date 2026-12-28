"""What a failed connect says on the card: the raw ssh or VPN error goes to the log, the card gets a sentence a
person can act on."""

import re

from ..core.config import ClusterConfig
from ..core.text import t

SSH_REFUSED = re.compile(r"permission denied \(([^)]*)\)", re.I)  # ssh's own words, with what it may still try

CANCELLED = t("backend.connect.cancelled")


def login_refused(cfg: ClusterConfig, username: str) -> str:
    """The card's words when the cluster asked for the password a second time: the one we sent was refused."""
    label = cfg.username_label or t("backend.connect.usernameWord")
    return t("backend.connect.wrongPassword", name=cfg.name, username=username, label=label)


# Duo's own words when it has turned an account off or locked it (2026-12-08, Wulver): the password was right
DUO_OFF = ("your account is disabled", "your account has been locked", "account has been locked out")


def duo_account_off(line: str) -> bool:
    """A line of the cluster's sign-in that says Duo turned the account off: not a wrong password."""
    low = line.lower()
    return any(words in low for words in DUO_OFF)


# 2026-12-08: Wulver's sign-in banner said "Wulver is out service for scheduled maintenance from 8:00 to 21:00 today",
# then it refused every password, and the card said the password was wrong. A line about maintenance alone (a link to
# the maintenance page, a date ahead) isn't one: it must also say the cluster is out.
OUT = ("out of service", "out service", "unavailable", "not available", "offline", "is down", "be down", "down for",
       "closed for")


def maintenance_notice(line: str) -> str:
    """The banner's sentence when a line of the sign-in says the cluster is down for maintenance, else ""."""
    low = line.lower()
    if "maintenance" not in low or not any(w in low for w in OUT):
        return ""
    text = line.strip()
    text = text[4:] if text.startswith("ssh:") else text
    return text.strip().strip("|").strip()


HOURS = re.compile(r"\b(from\s+)?(\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?\s+(?:to|until)\s+\d{1,2}(?::\d{2})?\s*"
                   r"(?:[ap]\.?m\.?)?|until\s+\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?)(\s*(?:today|tonight|tomorrow)\b)?",
                   re.IGNORECASE)
LINK = re.compile(r"https?://[^\s|<>\"']+")


def maintenance_hours(said: str) -> str:
    """"8:00 to 21:00 today" from the notice, or "" when it gives no hours."""
    m = HOURS.search(said)
    return " ".join(f"{m.group(2)} {m.group(3) or ''}".split()) if m else ""


def banner_link(line: str) -> str:
    """The first web address in a line of the sign-in, without the sentence's last full stop."""
    m = LINK.search(line)
    return m.group(0).rstrip(".,;:)") if m else ""


def maintenance_message(cfg: ClusterConfig, said: str = "") -> str:
    """Codex's words, the owner's pick (2026-12-08): the hours when the notice gives them; Details links to the page."""
    hours = maintenance_hours(said)
    return (t("backend.connect.maintenanceHours", name=cfg.name, hours=hours) if hours
            else t("backend.connect.maintenance", name=cfg.name))


def duo_account_off_message(cfg: ClusterConfig) -> str:
    return t("backend.connect.duoAccountOff", name=cfg.name)


# Duo's own words when it says no to a sign-in whose password was right (Duo's authentication proxy, pam_duo)
DUO_NO = {"login request denied": "denied", "request was denied": "denied", "login request timed out": "timeout",
          "request timed out": "timeout"}


def duo_said_no(line: str) -> str:
    """"denied" or "timeout" when a line of the sign-in is Duo saying no to the push or call, else ""."""
    low = line.lower()
    return next((why for words, why in DUO_NO.items() if words in low), "")


# pam_duo's words as it sends a push or a call by itself (its autopush setting), with no question
DUO_SENDS = ("autopushing login request", "calling your phone")


def duo_sends(line: str) -> bool:
    low = line.lower()
    return any(words in low for words in DUO_SENDS)


def duo_unclear_message(cfg: ClusterConfig) -> str:
    """Refused after Duo with no word from Duo: a push that wasn't approved, or a password refused by a cluster that
    asks Duo even after a wrong one. It can't be told which, so neither is blamed."""
    return t("backend.connect.duoOrPassword", name=cfg.name)


def duo_denied_message(cfg: ClusterConfig) -> str:
    """The password was right (Duo only asks after it), and then Duo said no: the push was denied or not approved."""
    return t("backend.connect.duoDenied", name=cfg.name)


# PAM's words when the password has expired (before "Current password:" / "New password:")
EXPIRED = ("password has expired", "required to change your password", "password change required",
           "must change your password")


def says_expired(line: str) -> bool:
    low = line.lower()
    return any(words in low for words in EXPIRED)


def must_change_message(cfg: ClusterConfig) -> str:
    """The password was right, but the cluster wants it changed first, which HPC Hub doesn't do for you."""
    return t("backend.connect.passwordExpired", name=cfg.name)


def email_not_id(cfg: ClusterConfig, username: str) -> str:
    """The user name is an email where the cluster wants its own ID (Yale's NetID): what to do, else "". A campus
    email for the cluster's own domain was made the ID before it got here (credentials.cluster_username)."""
    if getattr(cfg, "is_server", False) or "@" not in username:
        return ""
    return t("backend.connect.emailNotId", who=cfg.who, label=cfg.username_label or t("backend.connect.usernameWord"))


def plain(err: str, cfg: ClusterConfig, duo_asked: bool = True, username: str = "", key_new: bool = False) -> str:
    """A sentence for the card. Unknown errors pass through as they are (a Text keeps its key). duo_asked: Duo
    asked during this sign-in. A login that timed out before it did is not Duo's: "Duo wasn't approved in time" sent
    you to your phone for a push that never came (2026-12-06). username: the one the sign-in used. key_new: you
    added your key on the cluster's key page lately (key_added.py), which the cluster may not have picked up yet.
    ssh's own words always look like an email ("jdoe@host: Permission denied"): only username is looked at."""
    low = err.lower()
    if "permission denied" in low and (said := email_not_id(cfg, username)):
        return said
    refused = SSH_REFUSED.search(err[:err.rfind(")") + 1])  # after the last ) none can match: long texts are read once
    if refused and cfg.key_page and not getattr(cfg, "is_server", False):
        if key_new:
            return t("backend.connect.keyNotYet", who=cfg.who)
        # a key added outside HPC Hub leaves no note: the cluster's own words, and the wait as a possibility. Once
        # Duo asked, or with publickey no longer on ssh's list, the key had been taken, so it isn't that.
        if not duo_asked and "publickey" in refused.group(1).lower():
            return t("backend.connect.keyMaybeNew", error=err, who=cfg.who)
    if getattr(cfg, "is_server", False):  # a server you added: its key, never a password or Duo
        if "ssh login timed out" in low:
            return t("backend.connect.signInTooSlow")
        if "permission denied" in low:
            return t("backend.servers.keyRefused", name=cfg.name)
    if "ssh login timed out" in low:
        if cfg.second_factor == "duo" and duo_asked:
            return t("backend.connect.duoTooSlow")
        return t("backend.connect.signInTooSlow")
    if "vpn login timed out" in low:
        return t("backend.connect.vpnTooSlow")
    if "permission denied" in low and not cfg.key_page:
        if cfg.second_factor == "code":
            return t("backend.connect.codeRefused", name=cfg.name)
        label = cfg.username_label or t("backend.connect.usernameWord")
        return t("backend.connect.loginRefused", name=cfg.name, label=label)
    if "connection timed out" in low or "no route to host" in low or "could not resolve" in low:
        if cfg.vpn.enabled:
            return t("backend.connect.cantReachVpn", name=cfg.name)
        return t("backend.connect.cantReach", name=cfg.name)
    return err
