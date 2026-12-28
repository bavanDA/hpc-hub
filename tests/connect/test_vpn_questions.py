"""What the VPN's sign-in gives openconnect and takes back from it: its options, the answers to its questions, how it
is stopped, and what counts as signed in. openconnect itself is a stand-in (vpn.run_interactive)."""

from types import SimpleNamespace

import pytest

from hpc_hub.connect import vpn
from hpc_hub.core.config import ClusterConfig

GROUPS = "GROUP: [Students|Staff]:"


@pytest.fixture
def sign_in(monkeypatch):
    cfg = ClusterConfig(id="x", name="X", host="127.0.0.1", port=1)
    cfg.vpn.gateway, cfg.vpn.protocol, cfg.vpn.useragent, cfg.vpn.authgroup = "127.0.0.1", "gp", "Agent 1", "Staff"
    monkeypatch.setattr(vpn, "check_ca", lambda _argv: None)
    monkeypatch.setattr(vpn, "end_stale_sign_ins", lambda: [])
    made = SimpleNamespace(prompts=[], answers=[], code=0, out=["COOKIE='abc'"], err=[], duo=[], given=0)

    def run(argv, answer, log, **how):
        made.argv, made.how = argv, how
        made.answers = [answer(prompt) for prompt in made.prompts]
        return made.code, made.out, made.err

    def password() -> str:
        made.given += 1
        return "secret"
    monkeypatch.setattr(vpn, "run_interactive", run)
    tool = vpn.Vpn(cfg, lambda _line: None)
    tool.external_browser = "/none"
    made.go = lambda **more: tool.authenticate("jdoe", password, lambda prompt: f"asked {prompt}",
                                               lambda: None, **more)
    made.tool = tool
    return made


def test_openconnect_is_told_what_the_settings_say(sign_in):
    assert sign_in.go() == {"COOKIE": "abc"}
    assert sign_in.argv[1:] == ["--authenticate", "--protocol", "gp", "--user", "jdoe", "--external-browser", "/none",
                                *sign_in.tool.extra_args, "--useragent", "Agent 1", "--authgroup", "Staff", "127.0.0.1"]


def test_a_stop_reaches_openconnect(sign_in):
    """Else a sign-in that you stopped goes on, and sends its Duo push."""
    def stopped() -> bool:
        return True
    sign_in.go(cancelled=stopped)
    assert sign_in.how["cancelled"] is stopped and sign_in.how["timeout"] == 300


def test_each_question_gets_its_own_answer_and_duo_is_counted(sign_in):
    sign_in.prompts = [GROUPS, "Password:", "Duo passcode or option (1-3):", "Duo passcode or option (1-3):", "Odd?"]
    sign_in.go(duo=lambda prompt, times: sign_in.duo.append(times) or f"duo {times}")
    assert sign_in.answers == ["Staff", "secret", "duo 1", "duo 2", "asked Odd?"]
    assert sign_in.duo == [1, 2]  # the second one is never taken for the first: that would lock the account


@pytest.mark.parametrize("code,out,ok", [
    (0, ["COOKIE='abc'"], True), (1, ["COOKIE='abc'"], False), (0, ["HOST='x'"], False), (0, [], False)])
def test_only_an_ended_sign_in_with_a_cookie_counts(sign_in, code, out, ok):
    sign_in.code, sign_in.out, sign_in.err = code, out, ["Login went wrong", ""]
    if ok:
        assert sign_in.go() == {"COOKIE": "abc"}
    else:
        with pytest.raises(vpn.VpnError, match="Login went wrong"):
            sign_in.go()


def test_a_password_that_was_refused_is_not_sent_again(sign_in):
    sign_in.prompts = ["Password:", "Password:"]
    with pytest.raises(vpn.VpnError):
        sign_in.go()
    assert sign_in.given == 1 and sign_in.tool.password_refused is True
