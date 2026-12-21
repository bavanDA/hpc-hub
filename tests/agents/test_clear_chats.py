"""Settings > Clear chat previews and drafts: the kept chat lists go, and nothing else HPC Hub keeps."""

from hpc_hub.agents import chat_cache, chats
from hpc_hub.api.methods import reset as reset_api


def test_clear_removes_only_the_kept_chat_lists(tmp_path, monkeypatch):
    cache, config, home = tmp_path / "cache", tmp_path / "config", tmp_path / "home"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    kept = [chats.Chat("c1", "/home/jdoe", "Fix build", "fix it", "done", 5, 10, "-home-jdoe")]
    chat_cache.remember("wulver\nclaude\n", kept, {"home": "/home/jdoe"})
    chat_cache.remember("wulver\ncodex\n", kept, {"home": "/home/jdoe"})
    (cache / "hpc-hub" / "chats" / "half.tmp").write_text("{")
    others = [cache / "hpc-hub" / "hpc-hub.log", cache / "hpc-hub" / "dictionary" / "word.json",
              cache / "hpc-hub" / "limits-wulver.json", config / "hpc-hub" / "app.toml",
              config / "hpc-hub" / "clusters.toml", home / ".claude" / "projects" / "-home-jdoe" / "c1.jsonl",
              home / ".codex" / "sessions" / "c2.jsonl"]
    for f in others:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("kept")

    assert reset_api.clear_chats() == {"lists": 2}

    assert chat_cache.recall("wulver\nclaude\n") is None and chat_cache.recall("wulver\ncodex\n") is None
    from hpc_hub.core.toml_file import LOCK_BESIDE
    assert [f.name for f in (cache / "hpc-hub" / "chats").iterdir()] in ([], [LOCK_BESIDE])  # the empty save lock
    for f in others:
        assert f.read_text() == "kept", f


def test_clear_with_nothing_kept_yet(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert reset_api.clear_chats() == {"lists": 0}
