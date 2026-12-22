import shutil

import pytest

from hpc_hub.latex import notes
from tests.helpers import LocalShell


def test_a_place_is_a_line_a_pdf_spot_or_a_commit():
    assert notes.clean_place({"path": " main.tex ", "line": "0"}) == {"path": "main.tex", "line": 1}
    assert notes.clean_place({"page": "3", "x": "1.5"}) == {"page": 3, "x": 1.5, "y": 0.0}
    assert notes.clean_place({"hash": " abc123 "}) == {"hash": "abc123"}
    assert notes.clean_place({"path": "  "}) is None
    assert notes.clean_place("main.tex") is None


@pytest.mark.parametrize("place", [{"path": "/etc/passwd"}, {"path": "../x.tex"}, {"hash": "HEAD; rm -rf ~"}])
def test_a_bad_place_is_refused(place):
    with pytest.raises(ValueError):
        notes.clean_place(place)


# a damaged notes file is kept as a copy before the next note writes over it (2026-12-07: it showed no notes, and the
# next note replaced it: the hash check passed, as it was the damaged file's own hash)

class Said(LocalShell):
    def __init__(self):
        self.lines = []

    def log(self, line):
        self.lines.append(line)


HALF = '{"version": 1, "notes": [{"id": "a1b2c3d4", "text": "Say where Section 14 com'


def test_damaged_notes_are_kept_before_the_next_note_writes_over_them(tmp_path):
    sh, path = Said(), tmp_path / "hpc-hub" / "notes.json"
    path.parent.mkdir()
    path.write_text(HALF)
    read, digest = notes._read(sh, str(path))
    assert read == [] and digest
    kept = path.with_name("notes.json.bad")
    assert kept.read_text() == HALF
    assert f"Couldn't read this paper's notes; kept a copy at {kept}." in sh.lines
    assert notes._write(sh, str(path), [{"id": "e5f6a7b8", "text": "Send the reply to mygroup"}], digest)
    assert kept.read_text() == HALF and notes._read(sh, str(path))[0][0]["id"] == "e5f6a7b8"


class Without(LocalShell):
    """A system that doesn't have these commands."""

    def __init__(self, *names):
        self.gone = "".join(f"{n}() {{ return 127; }}; export -f {n}; " for n in names) + (
            'command() { case " %s " in *" ${2-} "*) return 1;; esac; builtin command "$@"; }; export -f command; '
            % " ".join(names))

    def argv(self, command, tty=False):
        return super().argv(self.gone + command)
    node_argv = argv


@pytest.mark.parametrize("gone", [["sha1sum"], ["sha1sum", "sha256sum"]])
def test_a_mac_without_the_gnu_tools_keeps_notes(tmp_path, gone):
    if not shutil.which("shasum"):
        pytest.skip("needs shasum")
    sh, path = Without(*gone), tmp_path / "hpc-hub" / "notes.json"
    assert notes._write(sh, str(path), [{"id": "a1", "text": "one"}], "")
    read, digest = notes._read(sh, str(path))
    assert notes._write(sh, str(path), [*read, {"id": "b2", "text": "two"}], digest)
    assert not notes._write(sh, str(path), [], digest)  # changed since that read
    assert [n["id"] for n in notes._read(sh, str(path))[0]] == ["a1", "b2"]


def test_a_system_that_cannot_check_what_arrived_says_so(tmp_path):
    path = tmp_path / "notes.json"
    path.write_text('{"version": 1, "notes": []}')
    sh = Without("sha1sum", "sha256sum", "shasum")
    with pytest.raises(notes.remote_fs.FsError, match="neither sha256sum nor shasum"):
        notes._write(sh, str(path), [{"id": "a1", "text": "one"}], notes._read(sh, str(path))[1])
    assert path.read_text() == '{"version": 1, "notes": []}' and list(tmp_path.iterdir()) == [path]


def test_damaged_notes_that_cant_be_copied_are_left_as_they_are(tmp_path, monkeypatch):
    path = tmp_path / "notes.json"
    path.write_text(HALF)

    def full(ssh, where):
        raise notes.remote_fs.FsError("Disk quota exceeded")
    monkeypatch.setattr(notes.remote_fs, "keep_bad_copy", full)
    with pytest.raises(RuntimeError, match="or keep a copy of them, so they are left as they are: Disk quota"):
        notes._read(Said(), str(path))
    assert path.read_text() == HALF
