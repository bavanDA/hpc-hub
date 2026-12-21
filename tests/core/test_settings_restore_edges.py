"""Settings files from outside the app, at their edges: a settings backup from elsewhere (odd or damaged), and
clusters.toml or app.toml edited by hand. What the settings dialog refuses (api/methods/cluster_settings.py: control
characters in any text, wrong types) is refused on the way in from a backup too, before anything is set aside, and a
file that loads still loads after HPC Hub saves it. Made-up names only."""

import json
import tomllib

import pytest

from hpc_hub.core import config, credentials
from hpc_hub.core import settings_backup as backup
from hpc_hub.core.toml_file import merge, toml_value

BEFORE = '[app]\nappearance = "dark"\n'


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / ".config" / "hpc-hub"
    folder.mkdir(parents=True)
    (folder / "app.toml").write_text(BEFORE)
    monkeypatch.setattr(backup, "CONFIG_DIR", folder)
    vault: dict = {}
    monkeypatch.setattr(credentials, "save", lambda c, k, login: vault.__setitem__((c, k), login))
    return folder, vault


def _untouched(folder) -> bool:
    return (folder / "app.toml").read_text() == BEFORE and not list(folder.glob("before-import-*"))


@pytest.mark.parametrize("files", [["app.toml"], "app.toml", 7, [["app.toml", "x"]]])
def test_a_backup_whose_files_are_not_a_table_is_refused_before_anything_is_set_aside(home, files):
    """A backup whose files are a list is refused with a BackupError before anything is set aside."""
    folder, _ = home
    with pytest.raises(backup.BackupError):
        backup.restore({"files": files, "logins": []})
    assert _untouched(folder)


@pytest.mark.parametrize("files", [
    {"app.toml": {"app": {"appearance": "light"}}},  # not text
    {"app.toml": "[app\nappearance = 'light'\n"},  # not TOML
    {"layout.json": "{not json"},
    {"app.toml": "app = 5\n"},  # [app] that is no table
    {"clusters.toml": "clusters = []\n"},
    {"clusters.toml": '[clusters.wulver.profile]\nextra_args = "--qos=low\\nrm -rf ~"\n'},  # what the dialog refuses
    {"clusters.toml": '[clusters.srv-lab]\nkind = "server"\nname = "Lab\\u007f"\n'},
    {"app.toml": '[app]\nmono_font = "Mono\\u0000"\n'},
    {"app.toml": BEFORE, "clusters.toml": '[clusters.wulver]\nhost = "login\\r.example.edu"\n'},
])
def test_settings_the_dialog_would_refuse_are_refused_on_import_and_nothing_changes(home, files):
    """The settings API's rules (no control characters, the right shapes) apply on the way in from a backup too,
    and a file HPC Hub can't read again is refused."""
    folder, vault = home
    with pytest.raises(backup.BackupError):
        backup.restore({"files": files, "logins": [{"cluster": "wulver", "kind": "ssh", "username": "jdoe",
                                                    "password": "x"}]})
    assert _untouched(folder) and not vault


@pytest.mark.parametrize("files, key", [
    ({"app.toml": {"app": {"appearance": "light"}}}, "backend.core.backupFileNotText"),
    ({"app.toml": "[app\nappearance = 'light'\n"}, "backend.core.backupFileUnreadable"),
    ({"layout.json": "{not json"}, "backend.core.backupFileUnreadable"),
])
def test_a_backup_file_that_is_no_settings_says_so_in_the_apps_words(home, files, key):
    """The refusal reads from en.json: no English typed in the code ("not text") and no Python parser's words
    (tomllib's "Expected ']'", json's "Expecting property name") in what the person sees."""
    from hpc_hub.core.text import t
    name = next(iter(files))
    with pytest.raises(backup.BackupError) as e:
        backup.restore({"files": files, "logins": []})
    assert str(e.value) == t(key, file=name)
    assert "not text" not in str(e.value) and "Expect" not in str(e.value)


@pytest.mark.parametrize("login", [{"cluster": "wulver\n", "kind": "ssh"}, {"cluster": "wulver", "kind": "ssh\x00"},
                                   {"cluster": 5, "kind": "ssh"}, {"cluster": "wulver", "kind": "ssh", "username": 7}])
def test_a_login_of_another_shape_is_left_out_of_the_import_and_its_summary(home, login):
    folder, vault = home
    contents = {"files": {}, "logins": [login, {"cluster": "wulver", "kind": "vpn", "username": "jdoe",
                                                "password": "x"}]}
    assert backup.summary(contents)["logins"] == ["wulver (VPN)"]
    assert backup.restore(contents)["logins"] == 1 and list(vault) == [("wulver", "vpn")]


def test_good_settings_still_come_back(home):
    folder, _ = home
    files = {"app.toml": '[app]\nappearance = "light"\n', "layout.json": '{"tabs": ["a\\nb"]}',
             "clusters.toml": '[clusters.wulver]\nhost = "login.example.edu"\n'}
    got = backup.restore({"files": files, "logins": []})
    assert got["files"] == 3 and (folder / "app.toml").read_text() == files["app.toml"]
    assert list(folder.glob("before-import-*/app.toml"))[0].read_text() == BEFORE


@pytest.mark.parametrize("blob", [b"[" * 200_000 + b"]" * 200_000,
                                  b'{"format": "hpc-hub-backup", "v": 1, "kdf": ' + b"[" * 200_000 + b"]" * 200_000
                                  + b"}"])
def test_a_deeply_nested_file_is_not_a_backup(blob):
    """A deeply nested file is a BackupError."""
    with pytest.raises(backup.BackupError):
        backup.unseal(blob, "correct horse battery")


def test_a_clusters_file_that_loads_still_loads_after_it_is_saved(tmp_path):
    """A "\\u007f" escape loads, and the saved file holds an escape too, so it still loads."""
    f = tmp_path / "clusters.toml"
    f.write_text('[clusters.srv-lab]\nkind = "server"\nname = "Lab\\u007f"\nhost = "192.0.2.1"\n'
                 '[clusters.wulver]\nhost = "login.example.edu\\u007f"\n')
    clusters = config.load(f)
    assert any(c.id == "srv-lab" for c in clusters)
    config.save(clusters, f)
    tomllib.loads(f.read_text())
    assert [c.id for c in config.load(f)] == [c.id for c in clusters]


def test_an_app_file_that_loads_still_loads_after_it_is_saved(tmp_path):
    """The same for app.toml."""
    f = tmp_path / "app.toml"
    f.write_text('[app]\nmono_font = "x\\u007f"\nappearance = "dark"\n')
    config.save_app(config.load_app(f), f)
    assert tomllib.loads(f.read_text())["app"]["appearance"] == "dark"


def test_text_with_control_characters_keeps_its_default_when_loaded():
    """What the settings dialog refuses (cluster_settings.CONTROL) is left at its default when a file holds it."""
    app = config.AppSettings()
    merge(app, {"mono_font": "Mono\nrm -rf ~", "appearance": "dark\x7f", "hidden_groups": "a,b"})
    assert app.mono_font == "" and app.appearance == "system" and app.hidden_groups == "a,b"


def test_any_text_is_written_as_toml_reads_it_back():
    """Text TOML can hold reads back as it was; a lone surrogate, which it can't, is refused, never written as
    another character, and a backup holding one leaves that setting at its default."""
    for s in ["\x7f", "a\x00b", "\u2028", "tab\there", 'q"\\', "\U0001f642", "\x1b[31m"]:
        assert tomllib.loads(f"v = {toml_value(s)}\n")["v"] == s, s
    with pytest.raises(ValueError):
        toml_value("\ud83d")
    app = config.AppSettings()
    merge(app, {"mono_font": "Mono\ud83d", "hidden_groups": "a,b"})
    assert app.mono_font == "" and app.hidden_groups == "a,b"


def test_a_number_switch_keeps_its_default_when_written_as_on_or_off():
    """An int setting written as true keeps its default."""
    app = config.AppSettings()
    merge(app, {"terminal_font_size": True, "code_font_size": 15})
    assert app.terminal_font_size == 14 and app.code_font_size == 15


def test_files_that_round_trip_through_json_come_back_as_json(home):
    folder, _ = home
    backup.restore({"files": {"projects.json": json.dumps({"x": [1, "é"]})}, "logins": []})
    assert json.loads((folder / "projects.json").read_text()) == {"x": [1, "é"]}


@pytest.mark.parametrize("name", ["clusters.toml", "app.toml"])
def test_what_a_backup_holds_is_said_when_a_file_is_nested_too_deep(name):
    """What a backup holds (inspect, export) is said even when a settings file in it is nested past what the TOML
    reader can follow: the clusters are then not named."""
    deep = "x = " + "[" * 3000 + "1" + "]" * 3000 + "\n"
    got = backup.summary({"files": {name: deep}, "logins": []})
    assert got["files"] == [name] and got["clusters"] == []


def test_text_the_app_saves_from_elsewhere_is_one_line_so_a_backup_of_it_imports(home):
    """A value the app takes from elsewhere (a Globus collection's name) and saves holds no control character, so the
    settings it saves always import again."""
    folder, _ = home
    c = config.default_clusters()[0]
    c.globus.collection_name = "NJIT\nWulver\x1b[0m\x7f"
    config.save([c], folder / "clusters.toml")
    app = config.AppSettings()
    app.browser_profile = "Uni\tLab\r"
    config.save_app(app, folder / "app.toml")
    files = {n: (folder / n).read_text() for n in ("clusters.toml", "app.toml")}
    for text in files.values():
        assert "\\u00" not in text and "\\u007f" not in text, text
    backup.restore({"files": files, "logins": []})
    loaded = {x.id: x for x in config.load(folder / "clusters.toml")}[c.id]
    assert loaded.globus.collection_name == "NJITWulver[0m"
    assert config.load_app(folder / "app.toml").browser_profile == "UniLab"


@pytest.mark.parametrize("bad", ['[app]\nmono_font = "Mono\ud83d"\n', '{"x": "\udcff"}'])
@pytest.mark.xfail(strict=True, reason="text that can't be written as UTF-8 stops the restore halfway")
def test_a_backup_whose_file_holds_text_that_cant_be_written_is_refused_before_anything_moves(home, bad):
    """A settings file whose text holds a lone surrogate (JSON can carry one) is refused with a BackupError before
    anything is set aside or written: the settings there stay as they were, and no .import file is left."""
    folder, _ = home
    name = "app.toml" if bad.startswith("[") else "projects.json"
    with pytest.raises(backup.BackupError):
        backup.restore({"files": {"clusters.toml": "[clusters]\n", name: bad}, "logins": []})
    assert _untouched(folder) and not (folder / "clusters.toml").exists()
    assert not list(folder.glob(".*.import"))
