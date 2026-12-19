import pytest

from hpc_hub.compute.usage import accounts


def test_parse_usage():
    got = accounts.parse_usage("mygroup|181080000|16076854|962138433\nnew|1500||\njunk\n")
    assert [(u.account, u.quota, u.used, u.mine) for u in got] == [
        ("mygroup", 3018000, 267947, 267260), ("new", 25, 0, 0)]


def test_yale_getusage():
    import json
    rows = [{"su_hours": 100.4, "username": "jdoe"}, {"su_hours": 50.0, "username": "other"},
            {"su_hours": 10.0, "username": "jdoe"}]
    text = (f"@USER jdoe\n@ACCOUNT pi_abc\n{json.dumps({'fy': 'FY27', 'bill_rate': 0.0049, 'rows': rows}, indent=2)}\n"
            "@ACCOUNT broken\nnot json\n")
    assert accounts.parse_usage(text) == [accounts.AccountUsage("pi_abc", 0, 160, 110, "FY27", 0.0049)]


def test_expanse_su():
    assert accounts.parse_usage("abc123|SU|200000|11118|500\n") == [accounts.AccountUsage("abc123", 200000, 11118, 500)]


def test_clusters_without_limits_show_every_account():
    no_limits = accounts.parse_usage("pi_abc||3944920|34787225\nprio_abc||600|3600\n")
    assert [(a.account, a.quota) for a in no_limits] == [("pi_abc", 0), ("prio_abc", 0)]
    assert [a.account for a in accounts.parse_usage("a|60|0|0\nb||60|0\n")] == ["a"]  # limits known: those only


def test_script_is_valid_bash():
    import subprocess
    assert subprocess.run(["bash", "-n", "-c", accounts.USAGE]).returncode == 0
    assert "exit" not in accounts.USAGE  # runs in the long-lived shell


def test_an_account_that_cant_run_jobs_is_not_on_usage():
    # 2026-12-01: Delta's "noalloc" showed as a second, empty Delta allocation
    from types import SimpleNamespace
    ssh = SimpleNamespace(read=lambda script, timeout=60: SimpleNamespace(
        returncode=0, stdout="noalloc||0|0\nab12-delta-cpu||600|0\n", stderr=""))
    assert [a.account for a in accounts.account_usage(ssh)] == ["ab12-delta-cpu"]


def _junk(rng, depth=0):
    """A JSON value of any shape, as getusage could print in place of a number or a list."""
    r = rng.random()
    if depth > 2 or r < 0.5:
        return rng.choice([None, True, False, 0, -3, 2.5, "", "n/a", "12", "x" * 20, [], {}])
    if r < 0.75:
        return [_junk(rng, depth + 1) for _ in range(rng.randint(0, 3))]
    return {rng.choice(["rows", "su_hours", "username", "fy", "bill_rate"]): _junk(rng, depth + 1)
            for _ in range(rng.randint(0, 3))}


@pytest.mark.xfail(strict=True, reason="VA-p04: getusage JSON null, rows null or su_hours 'n/a' or a list raise "
                   "AttributeError/TypeError/ValueError outside the try, and the whole Usage list fails")
def test_getusage_one_odd_account_never_loses_the_others():
    import json
    import random
    rng = random.Random(4004)
    good = {"rows": [{"username": "me", "su_hours": 3}], "fy": "FY27"}
    fixed = [None, {"rows": None}, {"rows": [{"su_hours": "n/a", "username": "me"}]},
             {"rows": [{"su_hours": [1], "username": "me"}]}, {"rows": "x"}, {"bill_rate": "n/a"}, [1, 2]]
    cases = [[a] for a in fixed] + [[_junk(rng) for _ in range(rng.randint(1, 3))] for _ in range(300)]
    for answers in cases:
        text = "@USER me\n@ACCOUNT good\n" + json.dumps(good) + "\n" + "".join(
            f"@ACCOUNT a{k}\n{json.dumps(a)}\n" for k, a in enumerate(answers))
        got = accounts.parse_getusage(text)
        assert any(u.account == "good" and u.mine == 3 for u in got), (answers, got)
