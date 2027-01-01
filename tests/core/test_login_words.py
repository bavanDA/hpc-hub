"""The sign-in screens' words (hpc_hub/locales/en.json clusters.login) follow the house rules, and the sign-in test's
reasons all have words there, the same ones the backend sends."""

import re

from hpc_hub.core import my_key, text


def _all(value) -> list[str]:
    return [s for v in value.values() for s in _all(v)] if isinstance(value, dict) else [value]


def _broken(said: str) -> list[str]:
    rules = {r"\bif\b": "narrates a branch ('if')", r"\bLog ?in\b": "says Log in, not Sign in",
             "[–—]": "has a dash"}
    return [why for rule, why in rules.items() if re.search(rule, said, re.I if "if" in rule else 0)]


def test_house_rules():
    words = _all(text.lookup("clusters.login"))
    assert len(words) > 40
    bad = {s: _broken(s) for s in words if _broken(s)}
    assert not bad
    assert sum(s.count("{name}") for s in words) == 1  # the full name only in the title


def test_every_reason_has_words():
    for reason, key in my_key.TEST.items():
        assert isinstance(text.lookup(key), str), reason
        said = my_key.Result(reason, "Yale", "ssh: something").text
        assert getattr(said, "key", key) == key
    assert set(my_key.TEST) == {"ok", "not_yet", "no_vpn", "unreachable", "host_key", "new_key", "unfinished",
                                "no_ssh"}


def test_the_test_result_reaches_the_app_by_key():
    said = my_key.Result("not_yet", "Yale").text
    assert said.wire() == {"$t": "clusters.login.test.notYet", "en": said, "v": {"who": "Yale", "last": ""}}
    assert my_key.Result("unfinished", "Yale").text == "That didn't finish:"  # nothing after it: no space left
