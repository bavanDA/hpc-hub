"""PDF viewer and Read aloud edge cases as properties: Range headers (RFC 9110 section 14), the bounded PDF cache
(hpc_hub/pdf/cache.py: MAX_FILES, MAX_BYTES), and the read-aloud word timeline (every word highlighted once, in
order, and times never go backwards: align.fill_gaps)."""

import random
import urllib.request

import pytest

from hpc_hub.pdf import cache as pdf_cache
from hpc_hub.pdf.cache import PdfCache
from hpc_hub.pdf.readaloud import align, text
from hpc_hub.pdf.readaloud.stream import span
from hpc_hub.pdf.readaloud.text import Word
from tests.helpers import CASES
from tests.pdf.test_cache import FakeSsh


def test_range_headers_give_the_bytes_rfc_9110_names():
    """RFC 9110 14.1.2: 'bytes=a-b' is bytes a to b (b past the end means the end), 'bytes=a-' from a to the end,
    'bytes=-n' the last n bytes; one that starts past its own end or at or past the file's end can't be met."""
    rng = random.Random(1701)
    for case in range(CASES * 3):
        size = rng.randint(0, 50)
        a, b, n = rng.randint(0, 60), rng.randint(0, 60), rng.randint(0, 60)
        form = rng.choice(["ab", "a-", "-n"])
        header = {"ab": f"bytes={a}-{b}", "a-": f"bytes={a}-", "-n": f"bytes=-{n}"}[form]
        got = span(header, size)
        if form == "-n":
            want = (size - min(n, size), size - 1) if n and size else None
        else:
            last = min(b if form == "ab" else size - 1, size - 1)
            want = (a, last) if a < size and a <= last else None
        assert got == want, (case, header, size)
        if got:
            assert 0 <= got[0] <= got[1] < size


@pytest.mark.parametrize("header", ["bytes=0-1,5-6", "bytes=a-b", "items=0-1", "bytes=--1", "bytes=1-2-3"])
def test_range_headers_that_are_not_one_byte_range_are_refused(header):
    assert span(header, 100) is None


def test_the_cache_never_keeps_more_than_its_limits(tmp_path, monkeypatch):
    """The cache is bounded (MAX_FILES, MAX_BYTES; oldest out first): after any run of opens it holds at most that
    many files and bytes, its folder holds exactly the files it knows, and the file just opened is served whole."""
    monkeypatch.setattr(pdf_cache, "MAX_FILES", 3)
    monkeypatch.setattr(pdf_cache, "MAX_BYTES", 120)
    rng = random.Random(1702)
    c = PdfCache(parent=tmp_path / "cache")
    (tmp_path / "cache").mkdir()
    ssh = FakeSsh(b"", tmp_path)
    try:
        for case in range(30):
            ssh.payload = b"%PDF" + bytes(rng.randrange(256) for _ in range(rng.randint(0, 70)))
            path = f"/home/jdoe/p{rng.randint(1, 6)}.pdf"
            got = c.get("wulver", path, ssh, size=len(ssh.payload), mtime=rng.randint(1, 3))
            with urllib.request.urlopen(got["url"], timeout=30) as r:
                assert r.read() == ssh.payload, case
            on_disk = sorted(p.name for p in c._root.iterdir())
            assert len(c._entries) <= 3 and c._bytes <= 120, case
            assert c._bytes == sum(e[0] for e in c._entries.values()), case
            assert on_disk == sorted(e[3].name for e in c._entries.values()), case
    finally:
        c.close()


def words(names):
    return [Word(i, 1 + i // 50, n, (0, 0, 1, 1)) for i, n in enumerate(names)]


VOCAB = ["the", "data", "3.5", "percent", "data-sets", "\u2014", "(1)", "Fig.", "x", "\u201cQuoted.\u201d", "end.",
         "\ufb01nd", "a", "?", "e.g.", "naive"]


def test_chunks_say_every_speakable_word_once_in_reading_order():
    """Read aloud speaks the page in sentence-sized pieces (text.chunks) made in parallel: no word is said twice or
    skipped, and the order is the page's."""
    rng = random.Random(1703)
    for case in range(CASES):
        ws = words([rng.choice(VOCAB) for _ in range(rng.randint(0, 80))])
        budget = rng.randint(5, 120)
        got = [w for c in text.chunks(ws, budget) for w in c.words]
        assert [w.id for w in got] == sorted({w.id for w in got}), case
        assert {w.id for w in ws if text.speakable(w.text)} <= {w.id for w in got}, case
        for c in text.chunks(ws, budget):
            assert c.text and c.text == " ".join(text.display(w.text) for w in c.words if text.speakable(w.text))


def test_every_word_gets_a_time_and_times_never_go_backwards():
    """align.fill_gaps: 'Every word gets a span: unspoken ones share the gap around them; times never go backwards',
    whatever the voice said (extra words, skipped words, words split or joined)."""
    rng = random.Random(1704)
    for case in range(CASES):
        ws = words([rng.choice(VOCAB) for _ in range(rng.randint(1, 40))])
        said, clock = [], 0.0
        for w in ws:
            if rng.random() < 0.15:
                continue  # the voice skipped it
            parts = [w.text]
            if rng.random() < 0.1:
                parts = [w.text[:1], w.text[1:]] if len(w.text) > 1 else parts
            for p in parts + (["um"] if rng.random() < 0.1 else []):
                step = rng.uniform(0, 0.5)
                said.append((p, clock, clock + step))
                clock += step
        times = align.align(tuple(ws), said)
        assert set(times) <= {w.id for w in ws}, case
        filled = align.fill_gaps(ws, times, clock)
        assert [i for i, _, _ in filled] == [w.id for w in ws], case
        assert all(0 <= s < e for _, s, e in filled), case
        assert all(a[1] <= b[1] for a, b in zip(filled, filled[1:])), case


def test_times_never_go_backwards_even_when_the_voice_times_do():
    """The same promise for any spans the voice gives back, in any order (an edge-tts word boundary out of order,
    a resync after drift)."""
    rng = random.Random(1705)
    for case in range(CASES):
        ws = words(["w"] * rng.randint(1, 30))
        times = {}
        for w in ws:
            if rng.random() < 0.7:
                start = rng.uniform(0, 10)
                times[w.id] = (start, start + rng.uniform(0, 1))
        filled = align.fill_gaps(ws, times, 10.0)
        assert [i for i, _, _ in filled] == [w.id for w in ws], case
        assert all(a[1] <= b[1] for a, b in zip(filled, filled[1:])) and all(s < e for _, s, e in filled), case


def test_a_page_with_no_words_or_no_voice_is_quiet_not_an_error():
    assert text.chunks([]) == [] and align.align((), []) == {} and align.fill_gaps([], {}, 0.0) == []
    ws = words(["One", "two."])
    assert [i for i, _, _ in align.fill_gaps(ws, align.align(tuple(ws), []), 0.0)] == [0, 1]
