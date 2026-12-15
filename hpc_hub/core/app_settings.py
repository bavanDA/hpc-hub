"""App-wide settings, saved in app.toml."""

from dataclasses import dataclass


@dataclass
class AppSettings:
    globus_client_id: str = ""  # your Globus native app id (app.globus.org/settings/developers)
    browser_profile: str = ""  # Chrome profile name for links (e.g. "Uni"); empty = system browser
    # off: links open in the system browser with no question, and HPC Hub never looks at Chrome's profile list (its
    # names can be people's). On only when you turn it on (2026-12-02: a tester found the picker invasive)
    chrome_profiles: bool = False
    # experimental pages, each on its own (an older app.toml had one `experimental` for all three: load_app)
    experimental_papers: bool = False  # the Papers page
    experimental_skills: bool = False  # the Skills tab of Agents
    experimental_schedules: bool = False  # the Scheduled tab of Agents
    clusters: str = ""  # ids of the clusters you use, comma separated; empty = all of them; "none" = none
    select_to_copy: bool = True  # highlighting text in a terminal copies it
    select_everywhere: bool = False  # highlighting text anywhere in the window copies it (not in text boxes)
    right_click_paste: bool = False  # right-clicking a terminal pastes, instead of opening its menu
    monitor_bar: bool = True  # CPU, memory and network of the host under each terminal
    auto_reconnect: bool = True  # a dropped cluster connects again by itself once the network is back
    dictionary: bool = False  # click a word in a chat to see what it means (looked up online, the word only)
    appearance: str = "system"  # system (follows the computer), light, dark or a named one
    # 2026-12-12: the window's text in four sizes (menus, lists, tabs, dialogs: index.css --text-scale), and the font
    # of terminals and code, one found on the computer or "" for HPC Hub's own, with a size for each
    text_size: str = "normal"
    mono_font: str = ""
    terminal_font_size: int = 14
    code_font_size: int = 13
    # Windows and Linux: File, Edit, View, Go and Help across the top of the window (2026-12-02, the owner: "it
    # should be optional"); off by default. A Mac always has its own menu bar
    menu_bar: bool = False
    # the agent for a paper's Write message, Ask and Check my list (latex/assist/), Claude Haiku, Low at first
    paper_agent: str = "claude"
    paper_model: str = "haiku"
    paper_effort: str = "low"
    paper_split: bool = True  # Write message may suggest several commits
    beta_updates: bool = False  # updates from the beta channel too: fixes within minutes, less tested
    # a choice between HPC Hub's own VPN and the system's from before 2026-12-02; no longer read, since connecting
    # always uses HPC Hub's own (connect/vpn_local.py). Kept so app.toml files that have it load as before
    vpn_mode: str = ""
    # what a cluster card's VPN only connects (2026-12-15, owner): "hpc_hub", HPC Hub's own VPN (connect/vpn_local.py),
    # no administrator; or "computer", the system's VPN (the helper on Windows and macOS, NetworkManager on Linux),
    # which the browser and other programs use too. Connect is not affected
    vpn_only_for: str = "hpc_hub"
    hidden_groups: str = ""  # groups to bill left out of Get one: "wulver/2026-spring-...,sdsc/abc123"


EXPERIMENTS = ("experimental_papers", "experimental_skills", "experimental_schedules")
APPEARANCES = ("system", "light", "dark", "charcoal", "daylight", "frost", "dusk", "sand")
TEXT_SIZES = ("small", "normal", "large", "larger")
VPN_ONLY_FOR = ("hpc_hub", "computer")
FONT_SIZE_RANGE = (8, 40)  # points of a terminal's or an editor's text, both ends included
