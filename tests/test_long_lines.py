"""Long lines from a cluster, a server, a file or an agent are read in a time that grows with their length, also when
they repeat what is looked for without its end. Each took from seconds to minutes when read anew from every such place;
now all are well under a second, so the limit holds on a busy computer too. WAS is each reading as one plain pattern:
on short made-up texts both must give the same."""

import random
import re
from types import SimpleNamespace
from unittest import mock

import pytest

from hpc_hub.backup import agent, listfilter, policy
from hpc_hub.compute import job_text, jobs
from hpc_hub.compute.usage import busy, load, storage
from hpc_hub.connect import messages, prompts, vpn_helper, vpn_sso
from hpc_hub.core import downloads, scrub
from hpc_hub.globus import api, signin
from hpc_hub.latex import github
from hpc_hub.latex.assist import ask
from hpc_hub.multirun import ops
from hpc_hub.pdf.readaloud import dictionary, respelling
from hpc_hub.terminals import tmux
from tests.helpers import cpu_seconds

LONG = 500_000
LIMIT = 10  # seconds of the processor
SPACES = [" ", "  ", "\t", "\r", "\x0b", "\xa0"]
BLANK = [*SPACES, "\n", "\n\n", " \n "]
MIXED = "Aa1bCd2eFg3hIj4kLm"
WAS_KEY = re.compile(r"\b(ssh-(?:rsa|ed25519|dss)|ecdsa-sha2-[\w-]+|sk-[\w.@-]+openssh\.com)[ \t]+[A-Za-z0-9+/=]{20,}")
WAS_TOKENS = re.compile(
    r"\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*"
    r"|\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|sk-[\w-]{20,}|xox[abpr]-[\w-]{10,}|AKIA[0-9A-Z]{16}"
    r"|AIza[\w-]{35})|\b[0-9a-fA-F]{32,}\b"
    r"|(?<![\w/.<-])(?=[\w+=-]*\d)(?=[\w+=-]*[a-z])(?=[\w+=-]*[A-Z])[\w+=-]{32,}")
WAS_EMAIL = re.compile(r"(?<![\w.+-])[\w.%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
WAS_CHANGE = re.compile(r"\b(current|old|new|retype|re-enter|reenter|confirm)\b[^:]*password", re.I)
KEY_PAGE = SimpleNamespace(key_page="x", name="n", who="w", second_factor="", username_label="", is_server=False,
                           vpn=SimpleNamespace(enabled=False))


def first(pattern, text, flags=0, group=1):
    m = re.search(pattern, text, flags)
    return m.group(group) if m else ""


def hidden(kinds):
    """With the word that stays of a public key, its kind."""
    return lambda text: scrub._replace(text, kinds, lambda word: f"<{word if kinds is scrub._PUBLIC_KEY else ''}>")


def whole(pattern):
    return lambda text: pattern.sub(lambda m: f"<{m.group(1) if pattern is WAS_KEY else ''}>", text)


def citations(text):
    return [(c["ref"], c["path"], c["line"], c["page"]) for c in ask.parse_answer(f"x{text}x")["cites"]]


def was_citations(text):
    found = re.finditer(r"\[\[\s*(?:(?:page|p\.)\s*(\d+)|([^\[\]\n:]+?):(\d+)(?:\s*[-–]\s*(\d+))?)\s*\]\]", f"x{text}x",
                        re.I)
    return [(m.group(0), (m.group(2) or "").strip(), int(m.group(3) or 0), int(m.group(1) or 0)) for m in found]


def github_says(text):
    ssh = mock.Mock()
    ssh.run.return_value.stdout = ("@url=https://github.com/a/b\n@gh=gh\n@token=1\n"
                                   "@who=Logged in to github.com account jdoe\n")
    return str(github.explain(ssh, "/p", "", f"returned error: 403\n{text}"))


def github_said(text):
    said = [s for s in re.findall(r"^remote: (.+?)\.?\s*$", text, re.M) if github.auth_failed(s) or "denied" in s]
    return str(github.message("no-access", "a/b", "jdoe", said[0] if said else ""))


def not_copied(text):
    with mock.patch.object(listfilter, "lines_of", lambda path: [f"failed {text}"]):
        return listfilter.failures("", [])


def was_not_copied(text):
    m = re.search(r'"(.+)"[^"]*: (.+)$', f"failed {text}")
    return {listfilter.plain(m.group(1)): m.group(2)} if m else {}


def memory(text):
    try:
        return job_text.mem_text(text)
    except ValueError:  # "1.2.3G"
        return "no number"


def was_memory(text):
    m = re.fullmatch(r"([\d.]+)([KMGT]?)\w*", text.strip())
    return memory(m.group(1) + m.group(2)) if m else text


def opaque(text):
    return vpn_sso.parse_start(f"<sso-v2-login>u</sso-v2-login>{text}", "g").opaque


def key_refused(text):
    return messages.plain(f"x{text}", KEY_PAGE, duo_asked=False) != f"x{text}"


GATEWAY, DOMAIN = (f" is not a {x} this helper was set up for" for x in ("gateway", "DNS domain"))
OPAQUE = '<opaque is-for="sg">'
SESSION = '"session_required_single_domain":'
# name: (the reading, the same as one plain pattern, pieces of short texts, a long text)
READINGS = {
    "dashes": (lambda s: agent.DASHES.sub(", ", s), lambda s: re.sub(r"\s*[‒–—―−]\s*", ", ", s),
               [*BLANK, "—", "–", "-", "a"], "a" + " " * LONG + "b"),
    "a job's fields: a word": (jobs.FIELD_RE.findall,
                               lambda s: re.findall(r"([\w/:]+)=(.*?)(?=\s+[\w/:]+=|$)", s),
                               [*SPACES, "a", "b=", "=", "Key=", "/", ":", "x-", "é"], "a:1" * (LONG // 3)),
    "a job's fields: spaces": (jobs.FIELD_RE.findall, None, [], "a=" + " " * LONG + "-"),
    "a node's fields": (busy.FIELD.findall, lambda s: re.findall(r"(\w+)=(\S*)", s),
                        [*SPACES, "a", "b=", "=", "Key=1", "-", "é"], "a1a" * (LONG // 3)),
    "a job's memory": (memory, was_memory, ["1", "64", ".", "G", "M", "n", "_", " ", "-"], "1" * LONG + "~"),
    "a quota": (lambda s: first(storage.QUOTA_RE, s, group=0),
                lambda s: first(r"(\d+) GB(?: \(of (\d+) GB quota\))?", s, group=0),
                ["1", "23", " GB", " (of ", " GB quota)", " ", "a"], "1" * LONG),
    "a partition's GPUs": (load._gpus, lambda s: load._gpus(re.sub(r"\([^)]*\)", "", s)),
                           ["gpu:", "gpu:a:", "4", ",", "(IDX:0,2)", ")", " "], "(" * LONG),
    "a purge rule": (policy.parse_purged,
                     lambda s: int(first(r"^\s*scratch\b.*?\b(\d+)\s+days?\s*$", s, re.I | re.M) or 0),
                     [*BLANK, "scratch", "30", "7", " days", "day", "x", "\nscratch 60 days"], "\n" * LONG + "|"),
    "what rsync said": (not_copied, was_not_copied, ['"', '"/a/b"', "a", ": ", ":", " ", "x: y"], '"aa"' * (LONG // 4)),
    "screen's list": (tmux.SCREEN_RE.findall,
                      lambda s: re.findall(r"^\s+(\d+)\.(\S+)\s+\((?:\d.*?\)\s+\()?(Attached|Detached)\)", s, re.M),
                      [*BLANK, "\n\t7.pts-1.x", "\n7.x", "\t(Attached)", " (01/02 3)", "\t(Detached)", "("],
                      "\n" * LONG + "|"),
    "Duo's menu: texts": (prompts._sms_option, lambda s: first(r"^\s*(\d+)\.\s*SMS passcodes", s, re.I | re.M),
                          [*BLANK, "1", "2.", "\n3. ", "SMS passcodes", "a"], "\n" * LONG + "|"),
    "Duo's menu: a push": (lambda s: prompts.duo_reply(s, "push"),
                           lambda s: first(r"^\s*(\d+)\.\s*duo push", s, re.I | re.M) or "push",
                           [*BLANK, "1", "2.", "\n3. ", "Duo Push", "a"], "\n" * LONG + "|"),
    "Duo's menu": (prompts.duo_menu,
                   lambda s: bool(re.search(r"^\s*\d+\.\s*(duo push|phone call|sms passcodes?)\b", s, re.I | re.M)),
                   [*BLANK, "1", "2.", "\n3. ", "Duo Push", "phone call", "a"], "\n" * LONG + "|"),
    "a VPN's groups": (lambda s: prompts.group_choice(s, ""),
                       lambda s: first(r"\[([^\]]*)\]", s).split("|")[0].strip(), [*BLANK, "[", "]", "a", "|", "b"],
                       "[" * LONG),
    "a prompt with a name": (lambda s: prompts.classify(f"{s} password") == prompts.CHANGE,
                             lambda s: bool(WAS_CHANGE.search(re.sub(r"\S*@\S*", "", f"{s} password".strip()))),
                             [*BLANK, "a", "@", "new", " old ", ":"], '"' * LONG),
    "a prompt for a new password": (lambda s: prompts.classify(s) == prompts.CHANGE,
                                    lambda s: bool(WAS_CHANGE.search(s.strip().lower())),
                                    [*BLANK, "new", "New ", " old ", "re-enter", "Retype", "confirm", "conf\u0131rm",
                                     "password", " Password", "pa\u017f\u017fword", ":", "-", "_", "a", "\u0130"],
                                    "new " * (LONG // 4)),
    "ssh's no": (key_refused, lambda s: "publickey" in first(r"permission denied \(([^)]*)\)", s, re.I),
                 ["Permission denied (", "(", ")", "publickey", ",", "a", "\n"],
                 "permission denied (aa" * (LONG // 21)),
    "a gateway": (vpn_helper.untrusted_server, lambda s: first(rf"\b([a-z0-9.-]+){GATEWAY}", s),
                  ["a", "B", "2b.", "-", ".", "_", "é", " ", GATEWAY, DOMAIN], "2b." * (LONG // 3)),
    "a DNS domain": (vpn_helper.untrusted_domain, lambda s: first(rf"\b([A-Za-z0-9.-]+){DOMAIN}", s),
                     ["a", "B", "2b.", "-", ".", "_", "é", " ", GATEWAY, DOMAIN], "2b." * (LONG // 3)),
    "a text for cmd.exe": (lambda s: vpn_helper._cmd_quoted(s, path=False),
                           lambda s: '"' + re.sub(r"(\\+)$", r"\1\1", s) + '"', ["\\", "\\\\", "a", " ", "/"],
                           "\\" * LONG + "~"),
    "a VPN's tag": (lambda s: vpn_sso._tag(s, "x"), lambda s: first(r"<x[^>]*>(.*?)</x>", s, re.S).strip(),
                    ["<x", ">", "</x>", "a", "\n", "<x>", " "], "<x>" * (LONG // 3)),
    "a VPN's opaque part": (opaque, lambda s: first(f"{OPAQUE}.*?</opaque>", s, re.S, 0),
                            [OPAQUE, "</opaque>", "a", "\n", ">"], f"{OPAQUE}a</opaqu" * (LONG // 28)),
    "a collection's sign-in": (lambda s: api.session_domains({}, s),
                               lambda s: re.findall(r'"([^"]+)"', first(rf"{SESSION}\s*\[([^\]]*)\]", s)),
                               [SESSION, f"{SESSION} [", "[", "]", '"yale.edu"', ",", "\n"],
                               f"{SESSION}\n[a" * (LONG // 36)),
    "Globus's scopes": (lambda s: signin.merge_scopes([s]).partition("[")[2][:-1],
                        lambda s: " ".join(dict.fromkeys(first(r"\[(.*)\]$", s).split())),
                        ["[", "]", "a", " ", "urn:x", "*"], "[" * LONG),
    "a repo's address": (lambda s: ops.same_repo(f"x{s}", "x/a"),
                         lambda s: re.sub(r"(\.git)?/*$", "", f"x{s}".strip()) == "x/a",
                         ["/a", "/a", "/", "//", ".git", " "], "/" * LONG + "|"),
    "the desktop's folder": (lambda s: first(downloads.XDG_LINE, s),
                             lambda s: first(r'^\s*XDG_DOWNLOAD_DIR\s*=\s*"(.*)"\s*$', s, re.M),
                             [*BLANK, "XDG_DOWNLOAD_DIR", "XDG_DOWNLOAD_DIR=", '"', '"$HOME/x"', "#"],
                             "\t\n" * (LONG // 2) + "|"),
    "an answer's places": (citations, was_citations,
                           [*BLANK, "[[", "]]", "[", ":", "a", "page", "p.", "1", "-", "x.tex:3", "[[a:1]]"],
                           "[[" + "\t" * LONG + "|"),
    "GitHub's words": (github_says, github_said, [*BLANK, "\nremote: ", "denied", "a denied", ".", "..", "a"],
                       "remote: a a" + " " * LONG + "|"),
    "a word's sounds": (respelling._clean_ipa, lambda s: respelling._clean_ipa(re.sub(r"\([^)]*\)", "", s)),
                        ["(", ")", "a", "ə", "ˈ", ",", "/", " "], "(" * LONG),
    "a word's meaning": (dictionary._plain, lambda s: re.sub(r"<[^>]+>", "", s).strip(),
                         ["<", ">", "a", "</b>", " ", "\n"], "<a" * (LONG // 2)),
    "tokens: one word": (hidden(scrub._TOKENS), whole(WAS_TOKENS),
                         ["eyJ", "eyJhbGciOiJ", "abcdefghijk", "-", "_", ".", "+", "=", "/", "<", " ", "é", MIXED,
                          MIXED * 2, f"ghp_{MIXED * 2}", "sk-", f"sk-{MIXED * 2}", "xoxb-", "AKIA" + "Q7" * 8,
                          "0123456789abcdef" * 2, "a", "1", "Z"], "+a" * (LONG // 2)),
    "tokens: many starts": (hidden(scrub._TOKENS), None, [], "eyJabcdefghijk-" * (LONG // 15)),
    "keys": (hidden(scrub._PUBLIC_KEY), whole(WAS_KEY),
             ["ssh-ed25519", "ecdsa-sha2-", "ecdsa-sha2-nistp256", "sk-", "sk-ssh-ed25519@", "openssh.com",
              "sk-openssh.com", " ", "\t", " " + "AAAAB3Nz" * 3, "-", "@", ".", "x"], "sk-.--openssh." * (LONG // 14)),
    "emails": (hidden(scrub._EMAIL), whole(WAS_EMAIL),
               ["a", "j.doe", "%", "+", "-", ".", "_", "@", "b.com", "x-y.edu", "é", "1", " ", "<", "/"], "%" * LONG),
}


@pytest.mark.parametrize("name", READINGS)
def test_a_long_line_is_read_at_once(name):
    read, _, _, text = READINGS[name]
    start = cpu_seconds()
    read(text)
    assert cpu_seconds() - start < LIMIT


@pytest.mark.parametrize("name", [n for n, r in READINGS.items() if r[1]])
def test_what_is_read_is_what_one_plain_pattern_finds(name):
    read, was, pieces, _ = READINGS[name]
    pick, found = random.Random(name), set()
    for _ in range(4000):
        text = "".join(pick.choices(pieces, k=pick.randint(1, 10)))
        assert read(text) == was(text), repr(text)
        found.add(repr(was(text)))
    assert len(found) > 1  # some texts have what is looked for, some don't


def test_a_long_report_is_scrubbed_at_once_and_what_it_must_not_carry_is_gone():
    secret = f"ghp_{MIXED * 2}"
    text = f"{'+a' * (LONG // 2)} {secret} {'%' * LONG}jdoe@example.edu ssh-ed25519 {'AAAAC3Nz' * 5}"
    start = cpu_seconds()
    out = scrub.scrub(text)
    assert cpu_seconds() - start < LIMIT
    assert secret not in out and "example.edu" not in out and "AAAAC3Nz" not in out
