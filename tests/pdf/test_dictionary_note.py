"""Settings > Look up words in chats says where the looked-up word goes: every site the dictionary asks, and
Microsoft's speech service for a word without a recording (readaloud.say, narration through edge-tts)."""

import json
import urllib.parse
from pathlib import Path

from hpc_hub.api.methods import readaloud
from hpc_hub.pdf.readaloud import dictionary

EN = Path(dictionary.__file__).resolve().parents[2] / "locales" / "en.json"


def test_the_setting_names_every_site_that_gets_the_word():
    note = json.loads(EN.read_text(encoding="utf-8"))["app"]["settings"]["lookUpNote"]
    for url in (dictionary.FREE_DICT, dictionary.WIKTIONARY):
        host = urllib.parse.urlsplit(url).hostname
        assert host.removeprefix("api.") in note, host
    speech_domain = readaloud.SPEECH_HOST[0].split(".")[-2:]  # whole labels, so "notbing.com" would not count
    assert speech_domain == ["bing", "com"] and "Microsoft" in note
