"""The bug report scrubber (core/scrub.py) as properties: secrets made up at random, inside log lines made up at
random, never survive, and scrubbing twice changes nothing (its notes: "Every report runs through scrub() before it
is shown or sent ... Running it twice changes nothing"). Seeded cases, the same on every run (tests/helpers.py)."""

import random
import string

import pytest

from hpc_hub.core.scrub import Known, scrub
from tests.helpers import CASES, SHELL_CHARS, random_text

ALNUM = string.ascii_letters + string.digits
WORDS = ["Connecting", "to", "login.example.edu", "job", "1234", "failed:", "ok", "ssh", "->", "(", ")", "[x]", ",",
         "2026-12-19", "15:02:11", "exit", "code", "255"]
BEFORE = [" ", "\n", "\t", ": ", " (", "=", ", ", "\r\n"]
AFTER = [" ", "\n", ")", ",", ";", ".", "\r\n"]


def _token(rng, n, chars=ALNUM):
    return "".join(rng.choice(chars) for _ in range(n))


# the token kinds the scrubber's notes and patterns name: GitHub, OpenAI-style sk-, Slack, AWS and Google keys,
# JWTs (Globus and SSO pages hand them out), long hex session ids and base64 tokens
TOKENS = {
    "github": lambda r: "ghp_" + _token(r, r.randint(36, 40)),
    "github_pat": lambda r: "github_pat_" + _token(r, r.randint(22, 60), ALNUM + "_"),
    "sk": lambda r: "sk-" + _token(r, r.randint(20, 60), ALNUM + "-_"),
    "slack": lambda r: "xoxb-" + _token(r, r.randint(10, 40), ALNUM + "-"),
    "aws": lambda r: "AKIA" + _token(r, 16, string.ascii_uppercase + string.digits),
    "google": lambda r: "AIza" + _token(r, 35, ALNUM + "-_"),
    "jwt": lambda r: "eyJ" + ".".join(_token(r, r.randint(10, 60), ALNUM + "-_") for _ in range(3)),
    "hex": lambda r: _token(r, r.randint(32, 64), "0123456789abcdef"),
    "base64": lambda r: "Zx9" + _token(r, r.randint(29, 60), ALNUM + "+="),
}


def _line(rng, piece: str) -> str:
    ctx = [rng.choice(WORDS) for _ in range(rng.randint(0, 6))]
    return " ".join(ctx[:3]) + rng.choice(BEFORE) + piece + rng.choice(AFTER) + " ".join(ctx[3:])


@pytest.mark.parametrize("kind", sorted(TOKENS))
def test_generated_tokens_never_survive_in_generated_log_lines(kind):
    rng = random.Random(f"token-{kind}")
    for case in range(CASES):
        secret = TOKENS[kind](rng)
        text = _line(rng, secret)
        out = scrub(text)
        assert secret not in out, (case, text, out)
        assert "<hidden>" in out, (case, text, out)


KEYS = ["password", "Password", "PASSWORD", "passwd", "passphrase", "token", "access_token", "auth_token",
        "api_key", "api-key", "apiKey", "secret", "client_secret", "cookie", "sessionid", "session_id", "pwd",
        "otp", "totp", "X-Api-Key"]
FORMS = ["{k}={v}", "{k}: {v}", '"{k}": "{v}"', "'{k}': '{v}'", "{k} = {v}", "{k}={v}&page=2", "?{k}={v}",
         '{k}="{v}"']
VALUE = ALNUM + "!@#$%^*-_+./~"  # no quote, comma, ; & } ]: those end an unquoted value


def test_generated_key_value_secrets_never_survive():
    """key=value, key: value and "key": "value" where the key names a secret (scrub.py _KEY_VALUE)."""
    rng = random.Random("key-value")
    for case in range(CASES * 3):
        secret = rng.choice(ALNUM) + _token(rng, rng.randint(5, 30), VALUE)
        piece = rng.choice(FORMS).format(k=rng.choice(KEYS), v=secret)
        text = _line(rng, piece)
        out = scrub(text)
        assert secret not in out, (case, text, out)


def test_saved_passwords_with_any_characters_never_survive_anywhere():
    """Known.secrets: a saved password is hidden wherever it shows up, even where no key names it. Passwords hold
    any character people type: quotes, $, backslashes, spaces, regex characters."""
    rng = random.Random("saved-passwords")
    printable = "".join(c for c in SHELL_CHARS if c not in "\n\t")
    for case in range(CASES):
        secret = random_text(rng, 24, printable, least=4)
        if not secret.strip() or "<hidden>" in secret:
            continue
        noise = random_text(rng, 30, ALNUM + " :/._-()\n")
        text = noise + secret + rng.choice(AFTER) + noise + rng.choice(BEFORE) + secret
        out = scrub(text, Known(secrets={secret}))
        assert secret not in out, (case, text, out)


def test_known_names_go_as_whole_words_and_stay_inside_other_words():
    """A cluster user name becomes <user> as a whole word (jdoe in /home/jdoe or jdoe_old, not in jdoex), any case."""
    rng = random.Random("names")
    for case in range(CASES):
        name = rng.choice(string.ascii_lowercase) + _token(rng, rng.randint(2, 10), string.ascii_lowercase +
                                                           string.digits)
        word = name.upper() if rng.random() < 0.3 else name
        text = f"ssh -l {word} login.example.edu; cd /project/{word}/run; {name}x and x{name} stay"
        out = scrub(text, Known(users={name}))
        assert out == f"ssh -l <user> login.example.edu; cd /project/<user>/run; {name}x and x{name} stay", (case, out)


def test_scrubbing_twice_changes_nothing_on_generated_logs():
    """What the review window shows (report.preview) is scrubbed again by report.send: it must not change."""
    rng = random.Random("twice")
    known = Known(users={"jdoe"}, accounts={"abc123"}, hosts={"jdoe-laptop"}, homes={"/home/jdoe"})
    pieces = [lambda: TOKENS[rng.choice(sorted(TOKENS))](rng), lambda: "jdoe", lambda: "/home/jdoe/x",
              lambda: "jane@example.edu", lambda: "10.0.0.7", lambda: "Cookie: a=b",
              lambda: "Bearer " + _token(rng, 20),
              lambda: f"password={_token(rng, 10)}", lambda: random_text(rng, 12)]
    for case in range(CASES):
        text = " ".join(rng.choice(pieces)() for _ in range(rng.randint(1, 8)))
        once = scrub(text, known)
        assert scrub(once, known) == once, (case, text, once)


@pytest.mark.parametrize("line", ["Login(username='jdoe', password='hunter2')",
                                  'requests.post(url, token="abc123def").json()'])
def test_a_python_repr_with_a_secret_scrubs_the_same_twice(line):
    once = scrub(line)
    assert "hunter2" not in once and "abc123def" not in once
    assert scrub(once) == once


@pytest.mark.parametrize("line", ["openconnect --pass=hunter2 vpn.example.edu", "tool --pwd=hunter2 x",
                                  "duo --otp=482913 now", "passcode=482913", "PASSCODE: 482913", "pin=4829",
                                  "mount -o user=jdoe,pass=hunter2 //files.example.edu/x"])
def test_password_and_one_time_code_flags_are_hidden(line):
    """--pass=, --pwd=, --otp= and passcode= values are hidden. The window's own copy
    (app/src/components/report/diskLog.ts) hides the same keys."""
    once = scrub(line)
    assert "hunter2" not in once and "482913" not in once and "4829" not in once, once
    assert scrub(once) == once


def test_quoted_secrets_keep_their_quotes_so_what_follows_stays():
    """A quoted value is hidden inside its quotes, so scrubbing twice gives the same text."""
    rng = random.Random("quoted")
    for case in range(CASES):
        quote = rng.choice("'\"")
        line = (random_text(rng, 8, chars=ALNUM + " (") + f"password={quote}{_token(rng, 10)}{quote}"
                + rng.choice(AFTER) + random_text(rng, 8, chars=ALNUM + " ).,"))
        once = scrub(line)
        assert f"password={quote}<hidden>{quote}" in once and scrub(once) == once, (case, line, once)


def test_cutting_a_long_line_takes_no_longer_than_reading_it():
    """The cut looks back at most one word: a line of 8192 characters with no space, then a space, cut just past it,
    takes about as long as a short one."""
    import time

    from hpc_hub.core.scrub import WORD_MAX, cut_words
    line = "x" * WORD_MAX + " " + "y" * 100
    start = time.perf_counter()
    for _ in range(50):
        assert cut_words(line, WORD_MAX + 50) == line
        assert cut_words("x" * (3 * WORD_MAX), 2 * WORD_MAX) == "x" * (2 * WORD_MAX)
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize("line, kept", [
    ("run --password hunter2 next", "run --password <hidden> next"),  # an option's value after a space
    ("login --token abc123 --verbose", "login --token <hidden> --verbose"),
    ("mysql -u jdoe --db-password s3cr3t -h db", "mysql -u jdoe --db-password <hidden> -h db"),
    ("duo --otp 123456", "duo --otp <hidden>"),
    ("ssh --token-file /etc/hpc/tok", "ssh --token-file /etc/hpc/tok"),  # names where the secret is
    ("cmd --password --verbose", "cmd --password --verbose"),  # no value: the next option
    ("password=Tr0ub4dor&3 next", "password=<hidden> next"),  # an & is part of the value
    ("https://h.example.edu/x?a=1&password=x&b=2", "https://h.example.edu/x?a=1&password=<hidden>&b=2"),
    ("GET /cb?token=abc&state=ok&api_key=def#top", "GET /cb?token=<hidden>&state=ok&api_key=<hidden>#top"),
])
def test_option_values_and_values_with_an_ampersand_are_hidden(line, kept):
    once = scrub(line)
    assert once == kept and scrub(once) == once


LONG_KEYS = [  # keys that name a secret with a long name around it, as configuration files have them
    ("fs.s3a.bucket.nyc-tlc-trip-records-production-archive-2024-us-east-1.secret.key", "wJalrXUtnFEMI/K7MDENG/bPxRfi"),
    ("spring.cloud.gcp.secretmanager.projects.my-company-analytics-platform-prod-123456.secrets.db", "hunter2hunter2"),
    ("--hpc-hub-very-long-option-name-for-the-cluster-login-node-sso-session-token", "abc123def456"),
    ("x-amz-security-token-for-the-temporary-session-credentials-issued-by-sts-assume-role-with-saml", "FQoGZXIvYXdz"),
]


@pytest.mark.parametrize("key, value", LONG_KEYS)
def test_a_secret_whose_key_has_a_long_name_around_it_is_hidden(key, value):
    out = scrub(f"conf {key}={value} next")
    assert value not in out and out == f"conf {key}=<hidden> next"


def test_a_long_word_full_of_secret_names_is_scrubbed_in_about_the_time_it_takes_to_read_it():
    """A word as long as a cut keeps whole (8192 characters, no separator) made of names that mark a secret takes
    about as long to scrub as a short line, and a secret's key and value next to it are still hidden."""
    import time

    from hpc_hub.core.scrub import WORD_MAX
    words = ["password" * (WORD_MAX // 8), ("secret_" * WORD_MAX)[:WORD_MAX], ("token." * WORD_MAX)[:WORD_MAX],
             ("api-key" * WORD_MAX)[:WORD_MAX], ("&password" * WORD_MAX)[:WORD_MAX],
             ("--password" * WORD_MAX)[:WORD_MAX]]
    plain = ["a quick brown fox " * (WORD_MAX // 18)] * len(words)  # as long, in short words

    def fastest(texts):  # of five: a busy computer's pauses aren't the scrubber's
        rounds = []
        for _ in range(5):
            start = time.perf_counter()
            for w in texts:
                scrub(w)
            rounds.append(time.perf_counter() - start)
        return min(rounds)
    assert all(scrub(w) == w for w in words)
    took, usual = fastest(words), fastest(plain)
    assert took < 0.05 or took < 10 * usual, (took, usual)  # read once: the old pattern took 1000 times as long
    assert scrub(words[0][:200] + " db_password=hunter2") == words[0][:200] + " db_password=<hidden>"
    assert scrub("my.app.session_id.backup: abc123") == "my.app.session_id.backup: <hidden>"


@pytest.mark.parametrize("line, kept", [
    ('password="correct horse battery', 'password="<hidden>'),  # cut before its closing quote
    ("api_key='one two", "api_key='<hidden>"),
    ('api_key: "abc\\"def" tail', 'api_key: "<hidden>" tail'),  # an escaped quote inside
    ('token="a\\\\" next', 'token="<hidden>" next'),
])
def test_a_quoted_value_is_hidden_whole_even_cut_or_with_escaped_quotes(line, kept):
    assert scrub(line) == kept
    assert scrub(scrub(line)) == kept


def test_a_quoted_secret_the_cut_goes_through_is_hidden():
    from hpc_hub.core.scrub import cut_words
    text = "x" * 9990 + ' password="correct horse battery staple" tail'
    out = scrub(cut_words(text, 10000))
    assert "correct" not in out and "horse" not in out
