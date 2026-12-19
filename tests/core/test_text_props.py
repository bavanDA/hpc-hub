"""The backend's words (core/text.py, hpc_hub/locales/en.json) as properties over every backend text: each form of a
count has the same slots, every slot is filled with what was given, as it was given, and any Text reaches the app
as JSON it can read. Seeded cases (tests/helpers.py)."""

import json
import random
import re

import pytest

from hpc_hub.core import text
from hpc_hub.core.text import t, tn
from tests.helpers import CASES, random_text

SLOT = re.compile(r"\{(\w+)\}")
PLURAL = {"zero", "one", "two", "few", "many", "other"}


def _texts(tree=None, prefix="backend"):
    """Every backend key with its English: a sentence (str) or the forms of a count (dict of one/other)."""
    tree = text._english()["backend"] if tree is None else tree
    for k, v in tree.items():
        key = f"{prefix}.{k}"
        if isinstance(v, dict) and v and set(v) <= PLURAL:
            yield key, v
        elif isinstance(v, dict):
            yield from _texts(v, key)
        else:
            yield key, v


SENTENCES = [(k, v) for k, v in _texts() if isinstance(v, str)]
COUNTS = [(k, v) for k, v in _texts() if isinstance(v, dict)]


def test_the_words_file_has_backend_sentences_and_counts():
    assert len(SENTENCES) > 500 and len(COUNTS) > 10  # the control: the walk found them


def test_every_count_has_one_and_other_with_the_same_slots_and_n_in_other():
    """text.py: tn(key, n) picks "one" for 1 and "other" for the rest, and {n} is n: both forms must take the same
    values, or one of them shows a bare {slot} to someone."""
    bad = []
    for key, forms in COUNTS:
        if not {"one", "other"} <= set(forms) or "{n}" not in forms["other"]:
            bad.append((key, "forms"))
        elif set(SLOT.findall(forms["one"])) - {"n"} != set(SLOT.findall(forms["other"])) - {"n"}:
            bad.append((key, forms))
    assert not bad, bad


def test_every_slot_is_filled_with_the_value_given():
    """text.py: "{reason} in the text is filled in". Plain values (no braces) leave no slot behind and each shows."""
    rng = random.Random("fill")
    for key, english in SENTENCES:
        names = list(dict.fromkeys(SLOT.findall(english)))
        values = {n: random_text(rng, 12, "abcxyz0189 ./:-_\u00e9\U0001f642") for n in names}
        said = t(key, **values)
        assert not SLOT.search(said), (key, said)
        for n, v in values.items():
            assert v in said, (key, n, said)
    for key, forms in COUNTS:
        names = [n for n in dict.fromkeys(SLOT.findall(forms["other"])) if n != "n"]
        for n_value in (0, 1, 2, 7, 1000):
            said = tn(key, n_value, **{n: "v" for n in names})
            assert not SLOT.search(said) and (n_value == 1 or str(n_value) in said), (key, n_value, said)


@pytest.mark.xfail(strict=True, reason="text._fill replaces slot after slot in the finished string, so a value that "
                   "holds another slot's name is filled again: t('backend.core.cantRead', path='~/notes/{error}.md', "
                   "error='Permission denied') says \"Can't read ~/notes/Permission denied.md: Permission denied\"")
def test_a_value_is_put_in_as_it_is_even_with_braces_in_it():
    """A file name or a cluster's own error can hold braces (a template folder "{name}", a shell's "${error}"):
    what was given is what shows."""
    rng = random.Random("braces")
    wrong = []
    for key, english in SENTENCES:
        names = list(dict.fromkeys(SLOT.findall(english)))
        if len(names) < 2:
            continue
        values = {n: f"x{{{rng.choice(names)}}}y" for n in names}
        said = t(key, **values)
        expected = SLOT.sub(lambda m: values[m.group(1)], english)
        if said != expected:
            wrong.append(key)
    assert not wrong, f"{len(wrong)} texts, e.g. {wrong[:5]}"


def test_any_text_with_any_values_reaches_the_app_as_json_it_reads():
    """api/server.py sends each Text as {"$t", "v", "n", "en"} (text.wire); the app reads the key and values, and
    the English is the same sentence str() gives."""
    rng = random.Random("wire")
    keyed = [(k, list(dict.fromkeys(SLOT.findall(v)))) for k, v in SENTENCES]
    odd = [None, 0, -1, 2 ** 60, 1.5, True, "", "\u0000", "\U0001f642", "a\nb", ["x"], {"k": "v"}]
    for case in range(CASES):
        key, names = rng.choice(keyed)
        values = {n: rng.choice(odd + [random_text(rng, 10)]) for n in names}
        if names and rng.random() < 0.3:  # a Text inside a Text, as cluster_settings._joined makes them
            inner_key, inner_names = rng.choice(keyed)
            values[names[0]] = t(inner_key, **{n: "v" for n in inner_names})
        said = t(key, **values)
        back = json.loads(json.dumps(text.wire({"error": said}), default=str))["error"]
        assert back["$t"] == key and back["en"] == str(said), (case, key)
        assert set(back.get("v", {})) == set(values), (case, key)
