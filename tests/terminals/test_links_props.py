"""Links and pages in terminal output (terminals/links.py) as properties: what a program's own wrapping (a TUI box,
which xterm doesn't mark as wrapped, so scanLinks.ts can't join it) cuts at any column reads back whole, punctuation
around a link stays out of it, and nothing is made up. Seeded random cases, the same on every run."""

import random
import re

import pytest

from hpc_hub.terminals import links
from tests.helpers import CASES, SHELL_CHARS, random_text

WORDS = "Claude finished the job and wrote everything down in the project notes folder."
NAME_CHARS = "abcxyz019_-"
URL_CHARS = "abcdefXYZ0123456789-_~%=&"  # inside URL_PART_RE and RFC 3986 (no ".,;:" that classify() trims off the end)


def wrap(lines: list[str], width: int) -> str:
    """The screen as a program that cuts its own rows at width prints it."""
    rows = []
    for line in lines:
        rows += [line[i:i + width] for i in range(0, len(line), width)] or [""]
    return "\n".join(rows) + "\n"


def pages(text: str) -> list[str]:
    return [link.url for link in links.find_links(text) if link.kind == links.PAGE]


def random_page(rng: random.Random) -> tuple[str, str, str]:
    """(path, the line naming it, the page's file name)."""
    folders = ["".join(rng.choice(NAME_CHARS + ".") for _ in range(rng.randint(1, 12)))
               for _ in range(rng.randint(1, 6))]
    name = "".join(rng.choice(NAME_CHARS) for _ in range(rng.randint(1, 10))) + rng.choice([".html", ".htm", ".HTML"])
    path = rng.choice(["/home/jdoe/", "~/", "./", ""]) + "/".join(folders) + "/" + name
    line = rng.choice(["Wrote the summary to ", "Saved ", "", "  - see "]) + path + rng.choice([" for you.", "", "."])
    return path, line, name


# page-path-wrapped (feature-test-plan A7): links.page_paths says a path the screen wrapped is put back together
def test_a_page_path_a_program_cut_at_any_column_but_inside_its_ending_reads_back_whole():
    rng = random.Random(7)
    checked = 0
    for case in range(CASES * 2):
        path, line, name = random_page(rng)
        width = rng.randint(30, 160)
        ending = line.index(path) + len(path) - len(name) + name.rindex(".")
        if any(ending <= cut < ending + len(name) - name.rindex(".") for cut in range(width, len(line), width)):
            continue  # cut inside ".html": the next test
        checked += 1
        text = wrap([WORDS, line, "Have a look."], width)
        assert pages(text) == [path], f"case {case}: {text!r}"
    assert checked > CASES  # most cases are checked


@pytest.mark.xfail(strict=True, reason="a page path whose row ends inside its .html ending is lost (the next row "
                   "starts with 'tml' or '.html', which PAGE_RE doesn't take) or read as the .htm file next to it "
                   "(row 'report.htm', then 'l'), which the cluster doesn't have")
def test_a_page_path_cut_inside_its_html_ending_reads_back_whole():
    path = "/home/jdoe/thesis/notes/report.html"
    line = "Wrote the summary to " + path + " for you."
    ending = line.index(".html")
    for cut in range(ending, ending + 5):
        width = cut  # the row ends just there
        assert pages(wrap([WORDS[:width], line], width)) == [path], f"cut before {line[cut:cut + 5]!r}"


def random_url(rng: random.Random) -> str:
    tail = "".join(rng.choice(URL_CHARS) for _ in range(rng.randint(40, 240))) + "Z"
    return rng.choice([
        "https://accounts.google.com/o/oauth2/auth?client_id=12&redirect_uri=antigravity.google&state=" + tail,
        "https://claude.ai/oauth/authorize?code=true&client_id=" + tail,
        "https://claude.ai/code/session_" + tail,
        "https://antigravity.google.com/r/" + tail,
    ])


# links.unwrap: "a long OAuth sign-in URL wrapped across multiple rows" by a boxed TUI is joined (agy's sign-in page,
# the remote control link); a cut link opens the wrong page
def test_a_sign_in_or_remote_link_a_program_cut_at_60_columns_or_more_reads_back_whole():
    rng = random.Random(11)
    for case in range(CASES):
        url, width = random_url(rng), rng.randint(60, 200)
        text = wrap(["Open the URL below in your browser:", url, "After signing in, come back here."], width)
        found = [link.url for link in links.find_links(text) if link.kind != links.PAGE]
        assert found == [url], f"case {case} at {width} columns: {text!r}"


@pytest.mark.parametrize("width", [40, 50])
@pytest.mark.xfail(strict=True, reason="links.unwrap joins a row to the link above only when that row ends in '/' "
                   "or is at least 60 characters long, so in a terminal narrower than 60 columns (a split pane, the "
                   "phone) a wrapped sign-in link is not found and no sign-in banner shows")
def test_a_sign_in_link_wrapped_in_a_narrow_terminal_reads_back_whole(width):
    url = ("https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=1234567890&redirect_uri=https%3A"
           "%2F%2Fantigravity.google%2Foauth-callback&state=xyz123")
    text = wrap(["Open the URL below:", url, "After signing in, come back here."], width)
    assert [link.url for link in links.find_links(text)] == [url]


URL = "https://claude.ai/code/session_01abc"


@pytest.mark.parametrize("around", ["{}.", "{},", "{};", "({})", "[link]({})", '"{}"', "'{}'", "<{}>", "see {} now"])
def test_punctuation_around_a_link_stays_out_of_it(around):
    """A sentence's full stop, quotes and brackets are not part of a web address (RFC 3986 appendix C: delimiters
    around a URI in text)."""
    [link] = links.find_links(around.format(URL))
    assert (link.kind, link.url) == (links.REMOTE, URL)


@pytest.mark.xfail(strict=True, reason="URL_RE takes the backtick, so a link printed as `https://...` (a Markdown "
                   "code span) opens with a ` at its end; RFC 3986 has no ` in a URI")
def test_a_link_in_backticks_leaves_the_backticks_out():
    [link] = links.find_links(f"Remote control: `{URL}`")
    assert link.url == URL


@pytest.mark.parametrize("text, page", [
    ("open site/a.html:12:5", "site/a.html"), ("see `site/a.html`", "site/a.html"),
    ("see **site/a.html**", "site/a.html"), ("see (site/a.html), then", "site/a.html"),
    ('"site/a.html"', "site/a.html"), ("site/a.html#top", "site/a.html"), ("site/a.html?v=2", "site/a.html"),
    ("caf\u00e9/r\u00e9sum\u00e9.html", "caf\u00e9/r\u00e9sum\u00e9.html"), ("~/x/a.htm.", "~/x/a.htm"),
])
def test_a_page_named_with_line_numbers_markdown_or_unicode_is_just_its_path(text, page):
    """feature-test-plan A7: a path inside **bold**, inside backticks, with :12:5 line numbers, with trailing
    punctuation, with unicode (chat-path-in-bold, page-bar-cut-web-address)."""
    assert pages(text) == [page]


def test_a_link_or_page_is_never_made_up():
    """Every link found is on the screen (wrapped rows joined): random output never gives one that isn't. Square
    brackets and a port that isn't a number are left to the next test."""
    rng = random.Random(5)
    plain = [c for c in SHELL_CHARS if c not in "[]"]
    pieces = [*plain, "https://", "http://127.0.0.1:8000/", "/", ".html", "claude.ai/code/session_", "\n", "~/",
              "github.com/login/device", "AB12-CD34", "pairing code: ", "vscode.dev/tunnel/"]
    found = 0
    for case in range(CASES):
        text = random_text(rng, 60, pieces) + random_text(rng, 30, plain)
        flat = re.sub(r"\s", "", text)
        for link in links.find_links(text):
            found += 1
            got = link.code if link.kind == links.PAIR else link.url
            assert got and re.sub(r"\s", "", got) in flat, f"case {case}: {link} from {text!r}"
    assert found > CASES // 3  # the cases do hold links


@pytest.mark.parametrize("text", ["see https://slurm.schedmd.com[1] for more", "https://example.org]",
                                  "see [the docs](https://example.org] and", "Open http://localhost:PORT/ to see it"])
@pytest.mark.xfail(strict=True, reason="links.classify raises ValueError from urlsplit for a web address with [ or ] "
                   "after its host ('Invalid IPv6 URL', a footnote mark [1]) or a port that isn't a number "
                   "(http://localhost:PORT/), so terminals.links fails for the whole screen and no banner or page bar "
                   "shows while that text is on it (vscode_job.find_links reads a log with it too)")
def test_an_odd_web_address_gives_the_screens_other_links_and_no_error(text):
    found = links.find_links(text + "\nRemote control: " + URL)
    assert URL in [link.url for link in found]


@pytest.mark.parametrize("around", ["{}!", "{}?", "see [{}]", "{{x: {}}}", "{}?!"])
@pytest.mark.xfail(strict=True, reason="VA-p21: classify trims only '.,;:' off a link's end, where the app's "
                   "wrappedLinks.ts TRAILING trims .,;:!?'\")]}> too, so a link before ! or ] keeps it")
def test_a_link_ends_where_the_app_says_it_ends(around):
    """VA-p21: the same sentence punctuation is left off a link's end here as in the app window
    (app/src/components/terminals/wrappedLinks.ts TRAILING)."""
    [link] = links.find_links(around.format(URL))
    assert (link.kind, link.url) == (links.REMOTE, URL)


@pytest.mark.xfail(strict=True, reason="tunnel_name calls urlsplit, which raises ValueError on a '[' after the host; "
                   "the job's tunnel link comes from grep 'https://vscode.dev/tunnel/[^ ]*' over the job's log")
def test_a_tunnel_name_from_an_odd_link_is_empty_not_an_error():
    """Sibling of H23: vscode.info reads the tunnel's name from the last vscode.dev link in the job's log."""
    assert links.tunnel_name("https://vscode.dev[1]/tunnel/x") == ""
    assert links.tunnel_name("https://vscode.dev/tunnel/wulver-jdoe/home") == "wulver-jdoe"
