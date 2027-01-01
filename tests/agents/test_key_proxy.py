"""The key that stays on this computer: what the proxy lets through, adds, counts and refuses. A stand-in answers in
the API's place, and the cluster's side runs as real programs in a home of their own."""

import http.client
import http.server
import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time

import pytest

from hpc_hub.agents import key_links, key_proxy, key_relay
from hpc_hub.core import credentials
from hpc_hub.core.ssh import REFUSED, SshError

KEY = "sk-ant-" + "k" * 40
TAB = "hpchub-claude-123-ab12cd34"


def event(kind: str, **more) -> bytes:
    return f"event: {kind}\ndata: {json.dumps({'type': kind, **more})}\n\n".encode()


def answer(model="claude-opus-5-6", into=1000, out=100) -> list[bytes]:
    return [event("message_start", message={"model": model, "usage": {"input_tokens": into, "output_tokens": 1}}),
            event("content_block_delta", index=0, delta={"type": "text_delta", "text": "Hello"}),
            event("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": out}),
            event("message_stop")]


class Api(http.server.ThreadingHTTPServer):
    """Stands in for the API: keeps what it was sent, says what a test puts in `says`."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), ApiHandler)
        self.got: list[tuple[str, str, dict[str, str], bytes]] = []
        self.status, self.kind, self.says = 200, "text/event-stream", answer()
        self.more: dict[str, str] = {}
        self.go = threading.Event()  # set: nothing waits; a test that clears it holds the answer after its first piece
        self.go.set()


class ApiHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Api

    def log_message(self, *args) -> None:
        pass

    def _say(self) -> None:
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        self.server.got.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        self.close_connection = True
        self.send_response(self.server.status)
        self.send_header("Content-Type", self.server.kind)
        self.send_header("request-id", "req_1")
        self.send_header("Set-Cookie", "a=b")
        for k, v in self.server.more.items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for piece in self.server.says:
                self.wfile.write(piece)
                self.wfile.flush()
                self.server.go.wait(20)
        except OSError:
            pass

    do_GET = do_POST = _say


@pytest.fixture
def api(monkeypatch):
    server = Api()
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    monkeypatch.setattr(key_proxy, "_connect", lambda: http.client.HTTPConnection(*server.server_address, timeout=20))
    yield server
    server.go.set()
    server.shutdown()
    server.server_close()


def a_pass(**more) -> key_proxy.Pass:
    return key_proxy.Pass(**{"cluster": "wulver", "tab": TAB, "title": "Claude · thesis", "dollars": 5.0,
                             "ends": time.time() + 600, "node": "", **more})


class Client(http.client.HTTPConnection):
    """A connection to the proxy, as the agent's comes out of the link."""

    def __init__(self, p, key=KEY):
        super().__init__("127.0.0.1", 1, timeout=20)
        self.sock, theirs = socket.socketpair()
        self.sock.settimeout(20)

        def serve():
            with theirs:
                key_proxy.serve(theirs, lambda token: p if key_proxy.same(token, p.token) else None, lambda: key)
        threading.Thread(target=serve, daemon=True).start()


def ask(p, method="POST", path="/v1/messages?beta=true", body=None, token=None, key=KEY, **headers):
    c = Client(p, key)
    sent = json.dumps(body if body is not None else {"model": "claude-opus-5-6", "max_tokens": 10}).encode()
    c.request(method, path, sent if method == "POST" else None,
              {"Authorization": f"Bearer {token or p.token}", **{k.replace("_", "-"): v for k, v in headers.items()}})
    r = c.getresponse()
    return r.status, r.read(), dict(r.getheaders())


def words(data: bytes) -> str:
    return json.loads(data)["error"]["message"]


def until(true, wait=10.0):
    end = time.monotonic() + wait
    while not true():
        assert time.monotonic() < end, "it never came"
        time.sleep(0.02)


def test_the_key_is_added_here_and_the_pass_goes_no_further(api):
    p = a_pass()
    status, got, headers = ask(p, anthropic_beta="a,b", anthropic_version="2023-06-01", x_claude_code_session_id="s",
                               Cookie="c=1", X_Other="o")
    assert status == 200 and got == b"".join(answer()) and headers["request-id"] == "req_1"
    assert "Set-Cookie" not in headers
    [(method, path, sent, body)] = api.got
    assert (method, path) == ("POST", "/v1/messages?beta=true") and json.loads(body)["max_tokens"] == 10
    assert sent["x-api-key"] == KEY and "authorization" not in sent
    assert (sent["anthropic-beta"], sent["anthropic-version"], sent["x-claude-code-session-id"]) == (
        "a,b", "2023-06-01", "s")
    assert "cookie" not in sent and "x-other" not in sent and p.token not in str(sent)
    assert KEY not in str(headers) and KEY.encode() not in got


def test_the_address_is_always_anthropics():
    c = key_proxy._connect()
    assert isinstance(c, http.client.HTTPSConnection) and (c.host, c.port) == ("api.anthropic.com", 443)


@pytest.mark.parametrize("method,path", [
    ("POST", "/v1/files"), ("GET", "/v1/files"), ("POST", "/v1/messages/batches"), ("GET", "/v1/organizations/me"),
    ("POST", "/v1/messages/../files"), ("GET", "/v1/models/../files"), ("POST", "http://example.edu/v1/messages"),
    ("POST", "//example.edu/v1/messages"), ("GET", "/v1/messages"), ("POST", "/v1/messages?x=y"),
    ("POST", "/v1/messages%2f..%2ffiles"), ("POST", "/v1/messages#x")])
def test_other_addresses_are_refused(api, method, path):
    assert ask(a_pass(), method, path)[0] == 403
    assert api.got == []


@pytest.mark.parametrize("path", ["/v1/models", "/v1/models?limit=1000", "/v1/models/claude-opus-5-6"])
def test_the_list_of_models_goes_through(api, path):
    api.kind, api.says = "application/json", [b'{"data": []}']
    p = a_pass()
    assert ask(p, "GET", path)[:2] == (200, b'{"data": []}') and p.spent == 0


def test_a_wrong_pass_is_refused(api):
    status, got, _ = ask(a_pass(), token="hpchub-something-else")
    assert status == 403 and "Restart" in words(got) and api.got == []


def test_a_connection_is_used_again(api):
    p = a_pass()
    c = Client(p)
    for _ in range(3):
        c.request("POST", "/v1/messages", b'{"model": "claude-opus-5-6"}', {"Authorization": f"Bearer {p.token}"})
        assert c.getresponse().read() == b"".join(answer())
    c.request("HEAD", "/api/hello")
    assert c.getresponse().status == 200 and len(api.got) == 3


def test_what_it_cost_counts_and_the_limit_stops_the_next_one(api):
    p = a_pass(dollars=0.01)
    assert ask(p)[0] == 200
    until(lambda: p.spent)
    assert p.spent == pytest.approx((1000 * 4 + 100 * 20) / 1e6)
    assert ask(p)[0] == 200
    until(lambda: p.spent > 0.01)
    status, got, headers = ask(p)
    assert status == 403 and "$0.01" in words(got) and headers["x-should-retry"] == "false" and len(api.got) == 2


def test_an_answer_that_is_not_streamed_counts_too(api):
    api.kind = "application/json"
    api.says = [json.dumps({"model": "claude-haiku-4-5-20251001", "usage": {"input_tokens": 1000000,
                                                                          "output_tokens": 0}}).encode()]
    p = a_pass()
    ask(p)
    until(lambda: p.spent)
    assert p.spent == pytest.approx(1)


@pytest.mark.parametrize("usage,model,dollars", [
    ({"input_tokens": 1_000_000}, "claude-opus-5-6", 4),
    ({"output_tokens": 1_000_000}, "claude-sonnet-5-6", 10),
    ({"cache_read_input_tokens": 1_000_000}, "claude-opus-5-6", 0.2),
    ({"cache_creation_input_tokens": 1_000_000}, "claude-opus-5-6", 5),
    ({"cache_creation_input_tokens": 1_000_000, "cache_creation": {"ephemeral_1h_input_tokens": 1_000_000}},
     "claude-opus-5-6", 8),
    ({"input_tokens": 100_000}, "claude-haiku-5-5", 0.01),
    ({"input_tokens": 1_000_000}, "claude-haiku-5-5", 0.5),
    ({"input_tokens": 1_000_000, "speed": "fast"}, "claude-opus-5-5", 8),
    ({"output_tokens": 1_000_000}, "claude-something-9", 50),
    ({"output_tokens": 1_000_000}, "claude-fable-5-3", 50),
    ({"input_tokens": None, "server_tool_use": {"web_search_requests": 3}}, "claude-opus-5-6", 0.03),
])
def test_prices(usage, model, dollars):
    assert key_proxy.cost(model, usage) == pytest.approx(dollars)
    assert key_proxy.cost(model, {k: v for k, v in usage.items() if k != "server_tool_use"}, True) == pytest.approx(
        0 if "server_tool_use" in usage else dollars * 1.1)


def test_time_over_and_stop_refuse(api):
    status, got, _ = ask(a_pass(ends=time.time() - 1))
    assert status == 403 and "time" in words(got)
    status, got, _ = ask(a_pass(stopped=True))
    assert status == 403 and "stopped" in words(got) and api.got == []


def test_stop_ends_an_answer_that_is_being_written(api):
    api.go.clear()
    p = a_pass()
    c = Client(p)
    c.request("POST", "/v1/messages", b'{"model": "claude-opus-5-6"}', {"Authorization": f"Bearer {p.token}"})
    r = c.getresponse()
    assert r.read1(10)
    p.stopped = True
    api.go.set()
    with pytest.raises((http.client.IncompleteRead, OSError)):
        while True:
            if not r.read1(65536) and r.isclosed():
                break
    until(lambda: not p._held)


@pytest.mark.parametrize("streamed", [True, False])
def test_an_answer_cut_short_is_never_free(streamed, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(key_proxy.time, "monotonic", lambda: now[0])
    u = key_proxy.Usage(streamed, "claude-opus-5-6", 40_000)
    u.feed(event("ping") if streamed else b'{"model": ')
    now[0] += 20  # it thought, and showed nothing of it
    assert u.end() == {"output_tokens": 20 * key_proxy.A_SECOND, "input_tokens": 10_000}


def test_an_answer_nobody_waited_for_counts_from_when_it_was_asked(monkeypatch):
    monkeypatch.setattr(key_proxy.time, "monotonic", lambda: 130.0)
    assert key_proxy.Usage(False, "claude-opus-5-6", 400, 100.0).end()["output_tokens"] == 30 * key_proxy.A_SECOND


def test_a_big_request_is_set_aside_with_what_it_reads():
    p = a_pass(dollars=5)
    p.begin("claude-opus-5-6", 4_000_000)  # about a million tokens: 4 dollars
    with pytest.raises(key_proxy.Refused):
        p.begin("claude-opus-5-6", 4_000_000)


@pytest.mark.parametrize("status", [401, 403])
def test_an_answer_with_nothing_in_it_ends_once(api, status):
    api.status, api.says, p = status, [], a_pass()
    c = Client(p)
    for _ in range(2):  # the same connection again: nothing of the first answer is left in it
        c.request("POST", "/v1/messages", b'{"model": "claude-opus-5-6"}', {"Authorization": f"Bearer {p.token}"})
        r = c.getresponse()
        assert (r.status, r.read()) == (status, b"")


def test_an_answer_cut_short_counts_what_was_written():
    u = key_proxy.Usage(True, "claude-opus-5-6")
    u.feed(event("message_start", message={"model": "claude-opus-5-6", "usage": {"input_tokens": 10,
                                                                                "output_tokens": 1}}))
    for _ in range(50):
        u.feed(event("content_block_delta", index=0, delta={"type": "text_delta", "text": "x" * 300}))
    assert 3000 < u.end()["output_tokens"] < 8000


def test_only_so_many_at_once_and_in_a_minute():
    p = a_pass(dollars=500)
    places = [p.begin("claude-opus-5-6") for _ in range(key_proxy.AT_ONCE)]
    with pytest.raises(key_proxy.Refused) as e:
        p.begin("claude-opus-5-6")
    assert e.value.status == 429 and e.value.after
    for x in places:
        p.done(x, 0)
    for _ in range(key_proxy.A_MINUTE - key_proxy.AT_ONCE):
        p.done(p.begin("claude-opus-5-6"), 0)
    with pytest.raises(key_proxy.Refused) as e:
        p.begin("claude-opus-5-6")
    assert e.value.status == 429 and 1 <= e.value.after <= 61


def test_what_still_runs_counts_against_a_small_limit():
    p = a_pass(dollars=0.2)  # one answer of Opus sets 0.16 aside
    place = p.begin("claude-opus-5-6")
    with pytest.raises(key_proxy.Refused):
        p.begin("claude-opus-5-6")
    p.done(place, 0.01)
    p.begin("claude-opus-5-6")


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_the_api_refuses_is_said_in_words(api, status):
    api.status, api.kind = status, "application/json"
    api.says = [b'{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}']
    got = ask(a_pass())
    assert got[0] == 403 and "did not accept the API key" in words(got[1])


def test_the_apis_other_errors_come_back_as_they_are(api):
    api.status, api.kind, api.more = 529, "application/json", {"retry-after": "7", "x-should-retry": "true"}
    api.says = [b'{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}']
    status, got, headers = ask(a_pass())
    assert (status, got, headers["retry-after"], headers["x-should-retry"]) == (529, api.says[0], "7", "true")


def test_no_internet_here_is_said(monkeypatch):
    def nobody():
        raise OSError("no route")
    c = http.client.HTTPConnection("127.0.0.1", 9)
    monkeypatch.setattr(c, "connect", nobody)
    monkeypatch.setattr(key_proxy, "_connect", lambda: c)
    status, got, _ = ask(a_pass())
    assert status == 503 and "internet" in words(got)


@pytest.mark.parametrize("body,status", [(b"[]", 400), (b"no", 400)])
def test_a_request_that_is_not_one(api, body, status):
    p = a_pass()
    c = Client(p)
    c.request("POST", "/v1/messages", body, {"Authorization": f"Bearer {p.token}"})
    assert c.getresponse().status == status and api.got == []


def test_a_request_too_big_or_without_a_length(api):
    p = a_pass()
    for header, status in (("Content-Length: 99999999", 413), ("Transfer-Encoding: chunked", 411)):
        c = Client(p)
        c.sock.sendall(f"POST /v1/messages HTTP/1.1\r\nAuthorization: Bearer {p.token}\r\n{header}\r\n\r\n".encode())
        assert c.sock.recv(4096).startswith(f"HTTP/1.1 {status} ".encode())


def test_nothing_of_a_chat_or_a_key_is_in_the_log(api, capfd):
    p = a_pass()
    ask(p, body={"model": "claude-opus-5-6", "messages": [{"role": "user", "content": "my secret plan"}]})
    ask(p, "GET", "/v1/files")
    links = key_links.Links()
    links.add(p)
    links.stop()
    said = capfd.readouterr().err
    assert "agent key" in said and "1 requests" in said
    assert not any(x in said for x in ("secret plan", "Hello", KEY, p.token)) and p.token not in repr(p)


def test_saving_a_key(monkeypatch):
    kept = {}
    monkeypatch.setattr(credentials, "keyring_missing", lambda: False)
    monkeypatch.setattr(credentials, "save", lambda c, k, login: kept.update({(c, k): login.password}))
    with pytest.raises(ValueError, match="sk-ant-"):
        key_links.save("sk-proj-something")
    key_links.save(f"  {KEY}\n")
    assert kept == {key_links.KEY: KEY}
    monkeypatch.setattr(credentials, "keyring_missing", lambda: True)
    with pytest.raises(RuntimeError, match="keyring"):
        key_links.save(KEY)


# -- the cluster's side, as real programs ---------------------------------------------------------------

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the programs run on a cluster's Linux node")


class Node:
    """A node of a cluster: a home of its own, where the SSH stream's command and a tab's shell run."""

    def __init__(self, home):
        self.home = home
        self.env = {"HOME": str(home), "PATH": os.environ["PATH"]}
        self.streams: list[subprocess.Popen] = []
        self.away, self.why = False, "no way there"

    def open_stream(self, command):
        if self.away:
            raise SshError(self.why)
        mine, theirs = socket.socketpair()
        with theirs:
            self.streams.append(subprocess.Popen(["sh", "-c", command], stdin=theirs, stdout=theirs, env=self.env))
        return mine

    def write(self, token, link=key_links.link_name(""), seconds=600):
        subprocess.run(["bash", "-c", key_relay.WRITE, "_", TAB], input=key_relay.tab_file(token, link, seconds),
                       env=self.env, check=True, timeout=30)

    def tab(self, script: str = "") -> subprocess.Popen:
        """A tab's shell: says its port and pass, runs script, and stays until its stdin closes."""
        line = key_relay.claude_env(TAB) + f'echo "$ANTHROPIC_BASE_URL $ANTHROPIC_AUTH_TOKEN"; {script} read -r _'
        return subprocess.Popen(["bash", "-c", line], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=self.env,
                                text=True, start_new_session=True)

    @property
    def dir(self):
        return self.home / key_relay.DIR


@pytest.fixture
def node(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("n")
    n = Node(home)
    monkeypatch.setattr(key_links, "saved", lambda: KEY)
    monkeypatch.setattr(key_links, "TRY_AGAIN", (0.1,))
    yield n
    for p in n.streams:
        p.kill()
        p.wait()


def post(url: str, token: str):
    c = http.client.HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=20)
    c.request("POST", "/v1/messages", json.dumps({"model": "claude-opus-5-6", "x": "y" * 200_000}),
              {"Authorization": f"Bearer {token}"})
    r = c.getresponse()
    return r.status, r.read()


@linux
def test_from_a_tab_on_the_node_to_the_api_and_back(api, node):
    links = key_links.Links()
    p = a_pass()
    links.open(p, lambda: node)
    links.add(p)
    node.write(p.token)
    assert (node.dir.stat().st_mode & 0o777, (node.dir / TAB).stat().st_mode & 0o777) == (0o700, 0o600)
    with node.tab() as tab:
        url, token = tab.stdout.readline().split()
        assert token == p.token
        got = []
        many = [threading.Thread(target=lambda: got.append(post(url, token))) for _ in range(5)]
        for x in many:
            x.start()
        for x in many:
            x.join(20)
        assert got == [(200, b"".join(answer()))] * 5 and len(api.got[0][3]) > 200_000
        # the key is nowhere on the node: not in a file, a command line or a program's variables
        files = b"".join(f.read_bytes() for f in node.home.rglob("*") if f.is_file())
        seen = b""
        for pid in os.listdir("/proc"):
            if pid.isdigit() and int(pid) != os.getpid():
                for part in ("cmdline", "environ"):
                    try:
                        with open(f"/proc/{pid}/{part}", "rb") as f:
                            seen += f.read()
                    except OSError:
                        pass
        assert KEY.encode() not in files + seen and p.token.encode() in files

        # the connection is lost: the tab's address stays its own, says so, and works again by itself
        node.away = True
        node.streams[-1].kill()
        until(lambda: not next(iter(links._links.values())).up.is_set())
        status, said = post(url, token)
        assert status == 503 and "not connected" in words(said)
        node.away = False
        until(lambda: next(iter(links._links.values())).up.is_set())
        assert post(url, token)[0] == 200

        # Disconnect: the same pass gets nothing any more, and the stream there ends
        n = len(api.got)
        assert links.stop("wulver") == 1
        until(lambda: node.streams[-1].poll() is not None)
        assert post(url, token)[0] == 503 and len(api.got) == n and not list(node.dir.glob("*.sock"))
        node.write("-", key_relay.STOPPED)
        status, said = post(url, token)
        assert status == 403 and "stopped" in words(said)

        # the tab ends: so does its listener
        tab.stdin.close()
        tab.wait(20)
    port = int(url.rsplit(":", 1)[1])

    def free():
        with socket.socket() as s:
            return s.connect_ex(("127.0.0.1", port)) != 0
    until(free, 20)


@linux
def test_a_pass_works_only_from_its_own_node(api, node):
    links = key_links.Links()
    p = a_pass(node="n0042")
    links.add(p)
    assert links.find("wulver", "n0042", p.token) is p
    assert links.find("wulver", "n0043", p.token) is None and links.find("other", "n0042", p.token) is None


@linux
def test_two_nodes_that_share_a_home_each_have_their_link(api, node, monkeypatch):
    real = key_relay.link_command
    monkeypatch.setattr(key_links.key_relay, "link_command", lambda link, there="": real(link))  # no ssh in a test
    links = key_links.Links()
    for n in ("n1", "n2"):
        p = a_pass(node=n, tab=f"hpchub-claude-{n}")
        links.open(p, lambda: node)
        links.add(p)
    assert len(list(node.dir.glob("*.sock"))) == 2
    for p in links.live():
        node.write(p.token, key_links.link_name(p.node))
        with node.tab() as tab:
            assert post(*tab.stdout.readline().split())[0] == 200
            tab.stdin.close()
    links.stop()


@linux
def test_a_stop_elsewhere_leaves_a_tab_that_is_starting(node):
    links = key_links.Links()
    p = a_pass()
    links.open(p, lambda: node)
    links.stop("wulver", "some-other-tab")
    links.add(p)
    time.sleep(0.5)
    assert next(iter(links._links.values())).up.is_set()
    q = a_pass(tab="second")
    links.open(q, lambda: node)
    links.stop("wulver")  # Disconnect, while it starts
    with pytest.raises(RuntimeError, match="stopped"):
        links.add(q)
    until(lambda: next(iter(links._links.values())).ended)


@linux
def test_a_tab_that_ends_gives_its_pass_back(api, node):
    links = key_links.Links()
    p = a_pass()
    links.open(p, lambda: node)
    links.add(p)
    node.write(p.token)
    with node.tab() as tab:
        assert post(*tab.stdout.readline().split())[0] == 200
        tab.stdin.close()
        tab.wait(20)
        until(lambda: p.stopped)
    assert not links.live()


@linux
def test_a_node_that_is_gone_ends_its_passes(node, monkeypatch):
    monkeypatch.setattr(key_links, "NODE_GONE", 0.3)
    links = key_links.Links()
    p = a_pass()
    links.open(p, lambda: node)
    links.add(p)
    node.away = True
    node.streams[-1].kill()
    until(lambda: p.stopped)


@linux
def test_a_node_whose_streams_are_all_taken_is_not_gone(node, monkeypatch):
    monkeypatch.setattr(key_links, "NODE_GONE", 0.3)
    monkeypatch.setattr(key_links, "TRY_AGAIN", (0.2,))
    links = key_links.Links()
    p = a_pass()
    links.open(p, lambda: node)
    links.add(p)
    node.away, node.why = True, f"ssh: {REFUSED} (2 streams are open already)"
    node.streams[-1].kill()
    time.sleep(1.5)
    assert links.live() == [p] and not p.stopped
    links.stop()


@linux
def test_a_tab_that_ends_while_nobody_is_there_gives_its_pass_back_later(api, node, monkeypatch):
    monkeypatch.setattr(key_relay, "HOLDER", key_relay.HOLDER.replace("time.sleep(20)", "time.sleep(0.5)"))
    links = key_links.Links()
    p = a_pass()
    node.write(p.token)
    with node.tab() as tab:
        tab.stdout.readline()
        tab.stdin.close()
        tab.wait(20)
    time.sleep(4)  # it has noticed, and found nobody
    links.open(p, lambda: node)
    links.add(p)
    until(lambda: p.stopped)


@linux
def test_when_the_time_is_over_the_node_says_so_by_itself(node):
    node.dir.mkdir(parents=True)
    node.write("hpchub-x", seconds=0)
    with node.tab() as tab:
        status, said = post(*tab.stdout.readline().split())
        tab.stdin.close()
    assert status == 403 and "time" in words(said)


@linux
def test_ctrl_c_in_the_tab_and_a_proxy_there_leave_the_way_alone(node):
    node.write("hpchub-x")
    node.env["NO_PROXY"] = "example.edu"
    with node.tab('echo "$NO_PROXY $no_proxy";') as tab:
        url, token = tab.stdout.readline().split()
        assert tab.stdout.readline().split() == ["127.0.0.1,example.edu", "127.0.0.1"]
        os.killpg(tab.pid, 2)  # what Ctrl-C sends to all of the tab's own programs
        time.sleep(0.3)
        assert post(url, token)[0] == 503  # still there: nobody else can take its address while the tab lives
        tab.kill()


@linux
def test_a_node_without_an_answer_is_said(node, monkeypatch):
    monkeypatch.setattr(key_links, "FIRST_WAIT", 0.5)
    node.away = True
    with pytest.raises(RuntimeError, match="no way there"):
        key_links.Links().open(a_pass(), lambda: node)


@linux
def test_claude_does_not_start_when_its_way_here_fails(node):
    """No pass file's folder there: Claude must not start with another sign-in instead."""
    got = subprocess.run(["bash", "-c", key_relay.claude_env(TAB) + "echo started"], env=node.env,
                         capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
    assert "started" not in got.stdout and got.returncode


def test_commands_take_only_plain_names():
    for bad in ("", "a b", "$(x)", "../x", "a;b", "-x"):
        with pytest.raises(ValueError):
            key_relay.link_command("link-1", bad) if bad else key_relay.tab_file("t", bad)
        with pytest.raises(ValueError):
            key_relay.claude_env(bad)
    there = shlex.split(key_relay.link_command("link-1", "n0042"))
    assert there[:2] == ["exec", "ssh"] and "n0042" in there and "BatchMode=yes" in there


def test_a_stream_that_is_not_our_link_is_dropped():
    mine, theirs = socket.socketpair()
    with theirs:
        theirs.sendall(b"This account is closed. Ask the help desk.\n")
        mux = key_relay.Mux(mine, lambda conn: None)
        assert not mux.ready(2)
        mux.close()


@linux
def test_a_chat_without_the_key_is_forgotten_in_every_job(node):
    """Its file from a job that has ended would turn the key on again when you continue the chat."""
    def sh(line):
        return subprocess.run(["bash", "-c", line], env=node.env, capture_output=True, text=True, timeout=30).stdout
    node.dir.mkdir(parents=True)
    for name in ("hpchub-claude-1-3f2a9c1e", "hpchub-claude-2-3f2a9c1e", "hpchub-claude-1-other123"):
        (node.dir / name).write_text("x")
    assert sh(key_relay.had_file("3f2a9c1e")) == "here\n"
    sh(key_relay.forget("3f2a9c1e"))
    assert sh(key_relay.had_file("3f2a9c1e")) == ""
    assert [f.name for f in node.dir.iterdir()] == ["hpchub-claude-1-other123"]
