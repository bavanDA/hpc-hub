"""Preferences kept in app.toml: appearance, the browser for links, terminal settings, and experimental pages."""

import threading

from ...core import config
from ...core.text import t
from ..server import method

_lock = threading.Lock()  # one load, change, save at a time


def _json(app: config.AppSettings) -> dict:
    return {"browser_profile": app.browser_profile, "chrome_profiles": profiles_on(app),
            **{k: getattr(app, k) for k in config.EXPERIMENTS},
            "select_to_copy": app.select_to_copy, "right_click_paste": app.right_click_paste,
            "select_everywhere": app.select_everywhere,
            "new_terminal": app.new_terminal, "monitor_bar": app.monitor_bar, "dictionary": app.dictionary,
            "appearance": app.appearance, "menu_bar": app.menu_bar,
            "beta_updates": app.beta_updates,
            "text_size": app.text_size, "mono_font": app.mono_font,
            "terminal_font_size": app.terminal_font_size, "code_font_size": app.code_font_size}


def profiles_on(app: config.AppSettings) -> bool:
    """Links may open in a Chrome profile: turned on, or a profile picked before the switch existed."""
    return app.chrome_profiles or bool(app.browser_profile)


@method("preferences.get")
def get() -> dict:
    return _json(config.load_app(config.APP_FILE))


@method("preferences.set")
def set_(browser_profile: str | None = None, experimental_papers: bool | None = None,
         experimental_skills: bool | None = None, experimental_schedules: bool | None = None,
         experimental_several: bool | None = None, new_terminal: str | None = None,
         select_to_copy: bool | None = None, right_click_paste: bool | None = None,
         select_everywhere: bool | None = None, monitor_bar: bool | None = None,
         appearance: str | None = None, beta_updates: bool | None = None,
         dictionary: bool | None = None,
         chrome_profiles: bool | None = None, menu_bar: bool | None = None,
         text_size: str | None = None, mono_font: str | None = None,
         terminal_font_size: int | None = None, code_font_size: int | None = None) -> dict:
    """Change what is given and save; returns all preferences."""
    with _lock:
        app = config.load_app(config.APP_FILE)
        if chrome_profiles is not None:
            app.chrome_profiles = bool(chrome_profiles)
            if not chrome_profiles:
                app.browser_profile = ""  # off means off: links go to the system browser
        if browser_profile is not None and profiles_on(app):
            app.browser_profile = browser_profile.strip()
        for key, on in (("experimental_papers", experimental_papers), ("experimental_skills", experimental_skills),
                        ("experimental_schedules", experimental_schedules),
                        ("experimental_several", experimental_several)):
            if on is not None:
                setattr(app, key, bool(on))
        if select_to_copy is not None:
            app.select_to_copy = bool(select_to_copy)
        if select_everywhere is not None:
            app.select_everywhere = bool(select_everywhere)
        if right_click_paste is not None:
            app.right_click_paste = bool(right_click_paste)
        if new_terminal is not None:
            if new_terminal not in config.NEW_TERMINAL:
                raise ValueError(t("backend.settings.newTerminalIs", choices=", ".join(config.NEW_TERMINAL)))
            app.new_terminal = new_terminal
        if monitor_bar is not None:
            app.monitor_bar = bool(monitor_bar)
        if dictionary is not None:
            app.dictionary = bool(dictionary)
        if beta_updates is not None:
            app.beta_updates = bool(beta_updates)
        if menu_bar is not None:
            app.menu_bar = bool(menu_bar)
        if appearance is not None:
            if appearance not in config.APPEARANCES:
                raise ValueError(t("backend.settings.appearanceIs", choices=", ".join(config.APPEARANCES)))
            app.appearance = appearance
        if text_size is not None:
            if text_size not in config.TEXT_SIZES:
                raise ValueError(t("backend.settings.textSizeIs", choices=", ".join(config.TEXT_SIZES)))
            app.text_size = text_size
        if mono_font is not None:
            app.mono_font = mono_font.strip().strip('"\'')[:80]  # a family name, not a CSS list
        low, high = config.FONT_SIZE_RANGE
        for key, size in (("terminal_font_size", terminal_font_size), ("code_font_size", code_font_size)):
            if size is not None:
                if isinstance(size, bool) or not isinstance(size, int) or not low <= size <= high:
                    raise ValueError(t("backend.settings.fontSizeIs", low=low, high=high))
                setattr(app, key, size)
        config.save_app(app, config.APP_FILE)
        return _json(app)
