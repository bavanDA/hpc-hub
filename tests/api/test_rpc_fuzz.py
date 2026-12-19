"""The window's line protocol under broken input: whatever a line holds, a request with an id gets exactly one answer,
the backend goes on serving, and every line it writes is JSON the window can read (app/src/rpc.ts JSON.parse)."""

import io
import json
import random
import time

import pytest

from hpc_hub.api import methods
from hpc_hub.api.server import METHODS, PART, Server, method


@method("fuzz.echo")
def _echo(value=None):
    return value


@method("fuzz.add")
def _add(a, b):
    return a + b


@method("fuzz.nan")
def _nan():
    return float("nan")


@method("fuzz.loop")
def _loop():
    a: list = []
    a.append(a)
    return a


def _strict(line: str) -> dict:
    """json.loads as JSON.parse reads it: NaN and Infinity are not JSON."""
    def refuse(name):
        raise ValueError(f"{name} is not JSON")
    return json.loads(line, parse_constant=refuse)


def _serve(lines: list[str]) -> list[dict]:
    out = io.StringIO()
    Server(out=out).serve(iter(lines))
    return [_strict(x) for x in out.getvalue().splitlines()]


def _call(params=None, rid=1, name="fuzz.echo") -> str:
    msg = {"jsonrpc": "2.0", "id": rid, "method": name}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg) + "\n"


GOOD = _call({"a": 2, "b": 3}, rid="good", name="fuzz.add")


def _good_answered(got: list[dict]) -> bool:
    return any(m.get("id") == "good" and m.get("result") == 5 for m in got)


def test_lines_that_are_not_json_each_get_a_parse_error_and_the_next_call_answers():
    rng = random.Random(1)
    junk = []
    for _ in range(60):
        raw = bytes(rng.randrange(256) for _ in range(rng.randint(1, 80)))
        line = raw.decode("utf-8", "replace").replace("\n", " ").replace("\r", " ")
        if line.strip():
            try:
                json.loads(line)
            except ValueError:
                junk.append(line + "\n")
    got = _serve(junk + [GOOD])
    errors = [m for m in got if m.get("error", {}).get("code") == -32700]
    assert len(errors) == len(junk) and all(m["id"] is None for m in errors)
    assert _good_answered(got)


def test_a_request_cut_off_anywhere_is_a_parse_error():
    whole = _call({"value": {"text": "caf\u00e9", "n": [1, 2, 3]}}, rid=9).strip()
    cuts = [whole[:i] + "\n" for i in range(1, len(whole))]
    got = _serve(cuts + [GOOD])
    assert sum(m.get("error", {}).get("code") == -32700 for m in got) == len(cuts)
    assert not any(m.get("id") == 9 for m in got) and _good_answered(got)


@pytest.mark.parametrize("line", ["5", '"text"', "[]", "[1, 2]", "null", "true", '{"id": 1}', '{"jsonrpc": "2.0"}'])
def test_json_that_is_no_request_is_an_invalid_request(line):
    got = _serve([line + "\n", GOOD])
    assert got[0] == {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    assert _good_answered(got)


@pytest.mark.parametrize("name", [5, None, True, "", "fuzz.", "FUZZ.ECHO", "fuzz.echo ", "__init__"])
def test_a_method_name_that_is_not_registered_is_method_not_found(name):
    got = _serve([_call(rid=4, name=name), GOOD])
    answer = next(m for m in got if m.get("id") == 4)
    assert answer["error"]["code"] == -32601
    assert _good_answered(got)


@pytest.mark.parametrize("params", ["abc", 7, 2.5, True, [1, 2, 3], {"a": 1}, {"a": 1, "b": 2, "c": 3},
                                    {"a": "x", "b": 1}, [[1], {"b": 2}]])
def test_params_of_the_wrong_shape_give_an_error_answer(params):
    got = _serve([_call(params, rid=5, name="fuzz.add"), GOOD])
    answer = next(m for m in got if m.get("id") == 5)
    assert answer["error"]["code"] == -32000 and "ref" in answer["error"]["data"]
    assert _good_answered(got)


@pytest.mark.parametrize("rid", [0, -1, 2**53, 1.5, "", "\u00e9", "x" * 500])
def test_any_id_comes_back_as_it_was_sent(rid):
    got = _serve([_call({"value": 1}, rid=rid)])
    assert got == [{"jsonrpc": "2.0", "id": rid, "result": 1}]


def test_a_notification_that_fails_says_nothing_and_the_backend_goes_on():
    note = json.dumps({"jsonrpc": "2.0", "method": "fuzz.add", "params": {"a": "x"}}) + "\n"
    got = _serve([note, note, GOOD])
    assert got == [{"jsonrpc": "2.0", "id": "good", "result": 5}]


def test_a_huge_request_is_answered_whole_in_parts():
    value = "".join(random.Random(2).choice("ab\u00e9\"\\\n") for _ in range(3 * PART))
    out = io.StringIO()
    Server(out=out).serve(iter([_call({"value": value}, rid=3)]))
    parts = [_strict(x) for x in out.getvalue().splitlines()]
    assert len(parts) > 1
    assert {p["params"]["of"] for p in parts} == {len(parts)}
    whole = _strict("".join(p["params"]["s"] for p in sorted(parts, key=lambda p: p["params"]["i"])))
    assert whole == {"jsonrpc": "2.0", "id": 3, "result": value}


def test_a_huge_line_that_is_not_json_is_refused_without_its_text_in_the_log(capsys):
    secret = "hunter2-" + "x" * 2_000_000
    got = _serve(['{"jsonrpc":"2.0","id":1,"method":"clusters.login","params":{"password":"' + secret + "\n", GOOD])
    assert got[0]["error"]["code"] == -32700 and _good_answered(got)
    assert "hunter2" not in capsys.readouterr().err


def test_an_answer_that_cant_be_json_is_an_error_not_a_wait():
    got = _serve([_call(rid=6, name="fuzz.loop")])
    assert got[0]["id"] == 6 and got[0]["error"]["code"] == -32603


def test_an_answer_with_nan_is_still_json_the_window_reads():
    got = _serve([_call(rid=7, name="fuzz.nan")])
    assert [m["id"] for m in got] == [7] and got[0]["result"] is None


def test_nan_and_infinity_deep_in_an_answer_are_null_and_the_rest_is_kept():
    out = io.StringIO()
    Server(out=out).send({"jsonrpc": "2.0", "id": 8, "result": {"su": [1.5, float("inf")], "rate": -float("inf"),
                                                                 "used": (float("nan"), 2), "name": "jdoe"}})
    assert _strict(out.getvalue()) == {"jsonrpc": "2.0", "id": 8,
                                       "result": {"su": [1.5, None], "rate": None, "used": [None, 2], "name": "jdoe"}}


def test_many_broken_and_good_requests_mixed_get_one_answer_each():
    rng = random.Random(3)
    lines, expect = [], {}
    for i in range(300):
        kind = rng.choice(["good", "bad_params", "no_method", "junk", "note"])
        if kind == "good":
            lines.append(_call({"a": i, "b": 1}, rid=i, name="fuzz.add"))
            expect[i] = ("result", i + 1)
        elif kind == "bad_params":
            lines.append(_call({"a": i}, rid=i, name="fuzz.add"))
            expect[i] = ("error", -32000)
        elif kind == "no_method":
            lines.append(_call(rid=i, name=f"fuzz.none{i}"))
            expect[i] = ("error", -32601)
        elif kind == "junk":
            lines.append('{"jsonrpc": "2.0", "id": ' + str(i) + ", \n")
        else:
            lines.append(json.dumps({"jsonrpc": "2.0", "method": "fuzz.add", "params": [i, 1]}) + "\n")
    got = {m["id"]: m for m in _serve(lines) if m.get("id") is not None}
    assert set(got) == set(expect)
    for rid, (key, value) in expect.items():
        assert (got[rid]["result"] if key == "result" else got[rid]["error"]["code"]) == value, rid


def test_every_method_answers_an_unknown_parameter_with_an_error():
    """Each registered method, called with a parameter it doesn't take, is refused before it runs: an error answer
    for every one, in a moment, and none starts anything."""
    methods.load_all()
    names = sorted(n for n in METHODS if not n.startswith(("fuzz.", "test.")))
    out = io.StringIO()
    server = Server(out=out)
    start = time.monotonic()
    for i, name in enumerate(names):
        server.handle(_call({"__no_such_parameter__": 1}, rid=i, name=name))
        server.handle(json.dumps({"jsonrpc": "2.0", "id": f"p{i}", "method": name, "params": [0] * 40}))
    server.pool.shutdown(wait=True)
    server.slow_pool.shutdown(wait=True)
    got = {m["id"]: m for m in map(_strict, out.getvalue().splitlines()) if "id" in m}
    assert time.monotonic() - start < 30
    wrong = [names[i] for i in range(len(names)) if got.get(i, {}).get("error", {}).get("code") != -32000]
    wrong += [names[i] for i in range(len(names)) if got.get(f"p{i}", {}).get("error", {}).get("code") != -32000]
    assert len(names) > 100 and wrong == []
