from hpc_hub.terminals import links

OUT = """*
* Visual Studio Code Server
*
To grant access to the server, please log into https://github.com/login/device and use code AB12-CD34
Open this link in your browser https://vscode.dev/tunnel/bouchet-r101u05/home/jdoe
Web UI available at http://127.0.0.1:8000?tkn=abc123
see https://docs.example.org/x for help
"""


def test_find_links():
    found = {link.kind: link for link in links.find_links(OUT)}
    assert found[links.DEVICE_LOGIN].code == "AB12-CD34"
    assert found[links.TUNNEL].url == "https://vscode.dev/tunnel/bouchet-r101u05/home/jdoe"
    web = found[links.LOCAL_WEB]
    assert (web.host, web.port) == ("127.0.0.1", 8000)
    assert links.local_url(web, 40001) == "http://127.0.0.1:40001?tkn=abc123"
    assert len(found) == 3


def test_node_url():
    found = links.find_links("listening on http://r101u05.bouchet:8080/", node="r101u05")
    assert found[0].kind == links.LOCAL_WEB and found[0].port == 8080


def test_tunnel_name_and_urls():
    assert links.tunnel_name("https://vscode.dev/tunnel/yale/home/jdoe") == "yale"
    assert links.tunnel_name("https://vscode.dev/tunnel/n0043") == "n0043"
    assert links.tunnel_name("https://github.com/login/device") == ""
    assert links.tunnel_urls("yale", "/nfs/thesis/") == ("vscode-remote://tunnel+yale/nfs/thesis",
                                                    "https://vscode.dev/tunnel/yale/nfs/thesis")
    assert links.tunnel_urls("w", "")[1] == "https://vscode.dev/tunnel/w"


def test_remote_and_pair():
    text = ("Remote Control: https://claude.ai/code/session_01abc\n"
            "manual pairing code: XWVK-VU8N\nhelp at https://claude.ai/settings\n")
    kinds = [(k.kind, k.url, k.code) for k in links.find_links(text)]
    assert (links.PAIR, "", "XWVK-VU8N") in kinds
    assert (links.REMOTE, "https://claude.ai/code/session_01abc", "") in kinds
    assert not any(u.endswith("/settings") for _, u, _ in kinds)
    assert links.find_links('{"manualPairingCode":"AB12-CD34"}')[0].code == "AB12-CD34"


def test_link_split_over_lines():
    text = ("     Open                         \n     https://antigravity.google.com/r/           \n"
            "     0a7a6826-86ef-4822-807a-f531d8389996-v2      \n     on another device to take over.\n")
    [link] = links.find_links(text)
    assert link.kind == links.REMOTE
    assert link.url == "https://antigravity.google.com/r/0a7a6826-86ef-4822-807a-f531d8389996-v2"
    assert links.unwrap("see https://x.org/\nnext words here") == "see https://x.org/\nnext words here"


def test_device_login_only_on_real_sign_in_hosts():
    assert links.classify("https://github.com/login/device").kind == links.DEVICE_LOGIN
    assert links.classify("https://microsoft.com/devicelogin").kind == links.DEVICE_LOGIN
    assert links.classify("https://evil.example/login/device").kind == links.OTHER
    assert links.classify("https://devicelogin.evil.example/").kind == links.OTHER


def test_only_a_remote_control_link_counts_as_one():
    """Sign-in pages, docs and tips on the agents' sites are not remote control: the tab would show it on."""
    for url in ("https://antigravity.google/docs/install", "https://chatgpt.com/codex", "https://claude.ai/code",
                "https://antigravity.google.com/signin", "https://claude.ai/settings"):
        assert links.classify(url).kind != links.REMOTE, url
    assert links.classify("https://claude.ai/code/session_01abc").kind == links.REMOTE
    assert links.classify("https://antigravity.google.com/r/0a7a-v2").kind == links.REMOTE


def test_agent_sign_in_links_and_wrapped_oauth_url():
    # Antigravity Google OAuth URL wrapped across multiple lines inside agy's login TUI
    agy_out = (
        "Open the URL below in your browser:\n"
        "https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=123456\n"
        "7890&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback&state=xyz1\n"
        "23\n"
        "After authenticating, copy the code displayed in the browser.\n"
    )
    [agy_link] = links.find_links(agy_out)
    assert agy_link.kind == links.DEVICE_LOGIN and agy_link.code == ""
    assert agy_link.url.endswith("state=xyz123")

    # Codex device auth (4-5 char code)
    codex_out = "1. Open https://auth.openai.com/codex/device\n2. Enter code 3WOO-LO095\n"
    [codex_link] = links.find_links(codex_out)
    assert codex_link.kind == links.DEVICE_LOGIN and codex_link.code == "3WOO-LO095"

    # Claude & Cursor OAuth sign-in URLs
    assert links.classify("https://claude.ai/oauth/authorize?code=true").kind == links.DEVICE_LOGIN
    assert links.classify("https://cursor.com/loginDeepControl?challenge=abc").kind == links.DEVICE_LOGIN


# report 20261215-e74a68: a web address cut mid-word at the screen's edge (".../n" then "ews/education/a.html" on the
# next line) left its tail as a page, and the page bar tried to open a file of that name on the cluster
def test_the_tail_of_a_cut_web_address_is_not_a_page():
    text = ("Claude read the article and wrote a summary of it in the notes folder of the project for you.\n"
            "Read it at https://news.example.org/2026/12/15/some-very-long-article-name-that-goes-on/n\n"
            "ews/education/ai-agents-cracked-a-math-problem-5118579.html\n"
            "and say what you think.\n")
    assert [link for link in links.find_links(text) if link.kind == links.PAGE] == []


def test_a_page_named_under_a_short_address_line_still_counts():
    text = ("Claude read the article and wrote a summary of it in the notes folder of the project for you.\n"
            "see https://docs.example.org/x\nsite/index.html\n")
    assert [link.url for link in links.find_links(text) if link.kind == links.PAGE] == ["site/index.html"]
