import pytest

from hpc_hub.api.methods import preferences
from hpc_hub.core import config


@pytest.fixture
def app_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "APP_FILE", tmp_path / "hpc-hub" / "app.toml")
    return config.APP_FILE


OFF = {"experimental_papers": False, "experimental_skills": False, "experimental_schedules": False,
       "experimental_several": False}
# 2026-12-12: the window's text size, and the font and sizes of terminals and code
FONTS = {"text_size": "normal", "mono_font": "", "terminal_font_size": 14, "code_font_size": 13}
REST = {**FONTS}


def test_defaults(app_file):
    assert preferences.get() == {"browser_profile": "", "chrome_profiles": False, **OFF, "select_to_copy": True,
                                 "right_click_paste": False, "select_everywhere": False,
                                 "monitor_bar": True, "new_terminal": "node", "dictionary": False,
                                 "appearance": "system", "menu_bar": False,
                                 "beta_updates": False, **REST}


def test_set_saves_and_keeps_the_rest(app_file):
    config.save_app(config.AppSettings(globus_client_id="abc123"), app_file)
    on = {**OFF, "experimental_papers": True, "select_to_copy": True, "right_click_paste": False,
          "select_everywhere": False,
          "monitor_bar": True, "new_terminal": "node", "dictionary": False, "appearance": "system", "menu_bar": False,
          "beta_updates": False, **REST}
    assert preferences.set_(experimental_papers=True) == {"browser_profile": "", "chrome_profiles": False, **on}
    # a Chrome profile for links only with that switch on (off by default: test_browser.py)
    assert preferences.set_(chrome_profiles=True, browser_profile=" Uni ") == {"browser_profile": "Uni",
                                                                               "chrome_profiles": True, **on}
    saved = config.load_app(app_file)
    assert (saved.globus_client_id, saved.browser_profile, saved.experimental_papers) == ("abc123", "Uni", True)


def test_each_experiment_on_its_own(app_file):
    got = preferences.set_(experimental_skills=True)
    assert [got[k] for k in OFF] == [False, True, False, False]
    got = preferences.set_(experimental_schedules=True, experimental_skills=False)
    assert (got["experimental_skills"], got["experimental_schedules"]) == (False, True)


def test_the_old_single_switch_turns_all_three_on(app_file):
    app_file.parent.mkdir(parents=True)
    app_file.write_text("[app]\nexperimental = true\nappearance = \"dark\"\n")
    assert preferences.get() == {"browser_profile": "", "chrome_profiles": False, **{k: True for k in OFF},
                                 "select_to_copy": True,
                                 "right_click_paste": False, "select_everywhere": False,
                                 "monitor_bar": True, "new_terminal": "node", "dictionary": False,
                                 "appearance": "dark", "menu_bar": False,
                                 "beta_updates": False, **REST}
    preferences.set_(experimental_skills=False)  # saved in the new keys; the old one is gone
    text = app_file.read_text()
    assert "experimental = " not in text and "experimental_skills = false" in text
    assert "experimental_papers = true" in text
    app_file.write_text("[app]\nexperimental = false\n")
    assert preferences.get()["experimental_papers"] is False


def test_back_to_the_system_browser(app_file):
    preferences.set_(browser_profile="Uni")
    preferences.set_(browser_profile="", experimental_papers=False)
    assert preferences.get() == {"browser_profile": "", "chrome_profiles": False, **OFF, "select_to_copy": True,
                                 "right_click_paste": False, "select_everywhere": False,
                                 "monitor_bar": True, "new_terminal": "node", "dictionary": False,
                                 "appearance": "system", "menu_bar": False,
                                 "beta_updates": False, **REST}


def test_select_to_copy(app_file):
    assert preferences.set_(select_to_copy=False)["select_to_copy"] is False
    assert not config.load_app(app_file).select_to_copy


def test_monitor_bar(app_file):
    assert preferences.set_(monitor_bar=False)["monitor_bar"] is False
    assert not config.load_app(app_file).monitor_bar
    assert preferences.get()["select_to_copy"] is True


def test_appearance(app_file):
    assert preferences.set_(appearance="dark")["appearance"] == "dark"
    assert config.load_app(app_file).appearance == "dark"
    assert preferences.set_(appearance="frost")["appearance"] == "frost"
    assert preferences.set_(appearance="dark")["appearance"] == "dark"
    with pytest.raises(ValueError, match="Appearance"):
        preferences.set_(appearance="purple")
    assert preferences.get()["appearance"] == "dark"


def test_beta_updates(app_file):
    assert preferences.set_(beta_updates=True)["beta_updates"] is True
    assert config.load_app(app_file).beta_updates


def test_right_click_paste(app_file):
    assert preferences.get()["right_click_paste"] is False  # the menu, as before, unless you turn it on
    assert preferences.set_(right_click_paste=True)["right_click_paste"] is True
    assert config.load_app(app_file).right_click_paste


def test_select_to_copy_everywhere(app_file):
    assert preferences.get()["select_everywhere"] is False  # only terminals, unless you turn it on
    assert preferences.set_(select_everywhere=True)["select_everywhere"] is True
    assert config.load_app(app_file).select_everywhere


def test_there_is_no_vpn_choice_any_more(app_file):
    """Connecting always uses HPC Hub's own VPN (2026-12-02, owner: "make it enable always")."""
    assert "own_vpn" not in preferences.get()
    with pytest.raises(TypeError):
        preferences.set_(own_vpn=False)


def test_an_older_app_toml_with_the_vpn_switch_still_loads(app_file):
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text('[app]\nown_vpn = false\nvpn_mode = "helper"\nappearance = "dark"\n')
    assert preferences.get()["appearance"] == "dark" and "own_vpn" not in preferences.get()
    preferences.set_(monitor_bar=False)  # saving keeps the old field (nothing reads it) and drops the older one
    assert "own_vpn" not in app_file.read_text()
    assert config.load_app(app_file).vpn_mode == "helper"


def test_the_dictionary_is_off_until_you_turn_it_on(app_file):
    assert preferences.get()["dictionary"] is False  # nothing is looked up online unless you ask for it
    assert preferences.set_(dictionary=True)["dictionary"] is True
    assert config.load_app(app_file).dictionary
    assert preferences.set_(monitor_bar=False)["dictionary"] is True  # other changes keep it
    assert preferences.set_(dictionary=False)["dictionary"] is False


def test_the_menu_bar_is_off_until_turned_on_and_then_kept(app_file):
    assert preferences.get()["menu_bar"] is False
    assert preferences.set_(menu_bar=True)["menu_bar"] is True
    assert "menu_bar = true" in app_file.read_text()
    assert preferences.get()["menu_bar"] is True
    assert preferences.set_(monitor_bar=False)["menu_bar"] is True  # changing another keeps it
    assert preferences.set_(menu_bar=False)["menu_bar"] is False



def test_fonts_and_text_size(app_file):
    """2026-12-12: "the user must be able to change the fonts size of settings and tab text and also change the fonts
    in terminal or code"."""
    got = preferences.set_(text_size="large", mono_font=' "JetBrains Mono" ', terminal_font_size=16, code_font_size=12)
    assert {k: got[k] for k in FONTS} == {"text_size": "large", "mono_font": "JetBrains Mono",
                                          "terminal_font_size": 16, "code_font_size": 12}
    saved = config.load_app(app_file)
    assert (saved.text_size, saved.mono_font, saved.terminal_font_size, saved.code_font_size) == (
        "large", "JetBrains Mono", 16, 12)
    assert preferences.set_(mono_font="")["mono_font"] == ""  # back to HPC Hub's own
    assert preferences.get()["terminal_font_size"] == 16  # the rest stays


@pytest.mark.parametrize("bad", [{"text_size": "huge"}, {"terminal_font_size": 7}, {"code_font_size": 41},
                                 {"terminal_font_size": "14"}, {"code_font_size": True}, {"terminal_font_size": 12.5}])
def test_a_size_outside_the_range_is_refused(app_file, bad):
    with pytest.raises(ValueError):
        preferences.set_(**bad)
    assert {k: preferences.get()[k] for k in FONTS} == FONTS


def test_an_app_toml_edited_by_hand_falls_back_to_the_usual_sizes(app_file):
    app_file.parent.mkdir(parents=True)
    app_file.write_text('[app]\ntext_size = "giant"\nterminal_font_size = 200\ncode_font_size = 2\n')
    assert {k: preferences.get()[k] for k in FONTS} == FONTS


def test_where_a_new_terminal_opens(app_file):
    assert preferences.set_(new_terminal="login")["new_terminal"] == "login"
    assert config.load_app(app_file).new_terminal == "login"
    with pytest.raises(ValueError, match="node, login"):
        preferences.set_(new_terminal="moon")
