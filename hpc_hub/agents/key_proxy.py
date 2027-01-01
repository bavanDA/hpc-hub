"""Answers an agent on a cluster in the AI company's place, on this computer: it checks the tab's pass and limits,
adds the API key from this computer's keyring, and hands the request to api.anthropic.com and nowhere else. The key
is never sent to the cluster. What the log gets: counts, models and cost. Never a prompt, an answer, a pass or a key.

The cost is worked out here from the usage in each answer and Anthropic's published prices, so it is close, not the
bill. A limit stops the next request; the answers being written then still finish."""

import hmac
import http.client
import json
import re
import secrets
import socket
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler

from ..core import applog
from ..core.text import t

HOST = "api.anthropic.com"
MAX_BODY = 32 * 1024 * 1024  # the API's own limit for one request
AT_ONCE = 8  # requests of one tab running together
A_MINUTE = 60  # requests of one tab in a minute
IDLE = 300  # seconds a connection may wait for its next request
ANSWER = 600  # seconds the API may stay silent
ROUTES = {("POST", "/v1/messages"), ("POST", "/v1/messages/count_tokens"), ("GET", "/v1/models")}
MODEL_PAGE = re.compile(r"/v1/models/[A-Za-z0-9.-]{1,80}")
QUERY = re.compile(r"(?:(?:beta=true|limit=\d{1,4}|(?:after|before)_id=[A-Za-z0-9._-]{1,80})(?:&|$)){0,4}")
# dollars for a million tokens: input, output, a cache read (platform.claude.com/docs, Pricing, 2027-01-01). A cache
# write is 1.25 times the input for five minutes, twice it for an hour. The longest name that fits counts.
PRICES = {
    "claude-fable-5-2": (8, 40, 0.2), "claude-mythos-5-2": (8, 40, 0.2),
    "claude-fable-5-1": (10, 50, 0.25), "claude-mythos-5-1": (10, 50, 0.25),
    "claude-fable-5": (10, 50, 1), "claude-mythos-5": (10, 50, 1),
    "claude-opus-5-6": (4, 20, 0.2), "claude-opus-5-5": (4, 20, 0.2), "claude-opus-5": (5, 25, 0.5),
    "claude-opus-4": (5, 25, 0.5),
    "claude-sonnet-5-6": (2, 10, 0.1), "claude-sonnet-5-5": (2, 10, 0.1), "claude-sonnet-5": (2, 10, 0.2),
    "claude-sonnet-4": (3, 15, 0.3),
    "claude-haiku-5-5": (0.1, 0.5, 0.01), "claude-haiku-4-5": (1, 5, 0.1),
}
UNKNOWN = (10, 50, 1)  # a model newer than this list: the highest price, so that a limit never comes too late
HAIKU_LONG = 100_000  # tokens of a prompt above which Haiku 5.5 costs five times as much
SEARCH = 0.01  # dollars for one web search
HELD = 8000  # tokens of an answer set aside for each request that still runs
BYTES_A_TOKEN = 4  # of a request, about
A_SECOND = 60  # tokens an answer writes in a second, about
CHEAPEST = "claude-haiku-5-5"  # counting tokens and the list of models cost nothing: hardly anything set aside


def price(model: str) -> tuple[float, float, float]:
    found = max((p for p in PRICES if model == p or model.startswith(p + "-")), key=len, default="")
    return PRICES[found] if found else UNKNOWN


def cost(model: str, usage: dict, us_only: bool = False) -> float:
    """Dollars for one answer's usage, as the API reports it."""
    def n(where: dict, key: str) -> int:
        value = where.get(key)
        return value if isinstance(value, int) and value > 0 else 0
    into, out, read = price(model)
    made = usage.get("cache_creation")
    hour = n(made, "ephemeral_1h_input_tokens") if isinstance(made, dict) else 0
    written = max(n(usage, "cache_creation_input_tokens"), hour)
    kept = n(usage, "cache_read_input_tokens")
    total = (n(usage, "input_tokens") * into + (written - hour) * into * 1.25 + hour * into * 2 + kept * read
             + n(usage, "output_tokens") * out) / 1e6
    if model.startswith("claude-haiku-5-5") and n(usage, "input_tokens") + written + kept > HAIKU_LONG:
        total *= 5
    if usage.get("speed") == "fast":
        total *= 2
    if us_only:
        total *= 1.1
    tools = usage.get("server_tool_use")
    return total + (n(tools, "web_search_requests") * SEARCH if isinstance(tools, dict) else 0)


class Refused(Exception):
    """A request this proxy answers itself: an HTTP status, and words for the agent's screen."""

    def __init__(self, status: int, kind: str, words: str, after: int = 0):
        super().__init__(words)
        self.status, self.kind, self.after = status, kind, after


@dataclass
class Pass:
    """What one agent tab may use, for a while. Kept in memory only: HPC Hub closed, no pass is left."""
    cluster: str
    tab: str
    title: str
    dollars: float
    ends: float  # time.time()
    node: str = ""
    token: str = field(default_factory=lambda: "hpchub-" + secrets.token_urlsafe(32), repr=False)
    spent: float = 0.0
    requests: int = 0
    stopped: bool = False

    def __post_init__(self):
        self._lock = threading.Lock()
        self._starts: deque[float] = deque()
        self._held: dict[int, float] = {}

    @property
    def over(self) -> str:
        """Why no request goes through any more, "" while they do."""
        if self.stopped:
            return "stopped"
        if time.time() >= self.ends:
            return "time"
        return "money" if self.spent >= self.dollars else ""

    def answering(self, late: float) -> bool:
        """The time is over, and an answer that began before is still being written (late: seconds it may take)."""
        return self.over == "time" and bool(self._held) and time.time() < self.ends + late

    def begin(self, model: str, size: int = 0) -> int:
        """A place for one request of size bytes; Refused when a limit says no."""
        with self._lock:
            why = self.over
            if why:
                raise Refused(403, "permission_error", str(t(
                    f"backend.agentKey.over.{why}", dollars=f"{self.dollars:g}")))
            now = time.monotonic()
            while self._starts and now - self._starts[0] > 60:
                self._starts.popleft()
            into, out = price(model)[:2]
            hold = (HELD * out + size / BYTES_A_TOKEN * into) / 1e6
            # what still runs counts before its usage is known, so many at once can't run far past the limit
            if len(self._held) >= AT_ONCE or (self._held and self.spent + sum(self._held.values()) + hold
                                              > self.dollars):
                raise Refused(429, "rate_limit_error", str(t("backend.agentKey.busy")), 5)
            if len(self._starts) >= A_MINUTE:
                raise Refused(429, "rate_limit_error", str(t("backend.agentKey.busy")),
                              max(1, int(60 - (now - self._starts[0])) + 1))
            self._starts.append(now)
            self.requests += 1
            self._held[self.requests] = hold
            return self.requests

    def done(self, place: int, dollars: float) -> None:
        with self._lock:
            self._held.pop(place, None)
            self.spent += dollars


class Usage:
    """Reads the usage out of an answer as it goes by, streamed or whole. Nothing of it is kept."""

    def __init__(self, streamed: bool, model: str, size: int = 0, began: float | None = None):
        """size: bytes of the request, began: when it was sent (time.monotonic()), for an answer that ends before it
        says what it used."""
        self.streamed, self.model, self.usage = streamed, model, {}
        self._size, self._began = size, time.monotonic() if began is None else began
        self._rest = b""
        self._letters = 0
        self._whole = False  # the last usage of a stream came

    def feed(self, data: bytes) -> None:
        self._rest += data
        if not self.streamed:
            return
        *lines, self._rest = self._rest.split(b"\n")
        for line in lines:
            if line.startswith(b"data:"):
                self._event(line[5:])

    def _event(self, raw: bytes) -> None:
        if b'"usage"' not in raw:
            self._letters += len(raw) - 90 if b"_delta" in raw else 0
            return
        try:
            event = json.loads(raw)
        except ValueError:  # quiet: not an event of ours to read; the agent gets it as it came
            return
        if not isinstance(event, dict):
            return
        message = event.get("message")
        if event.get("type") == "message_start" and isinstance(message, dict):
            self._take(message)
        elif event.get("type") == "message_delta":
            self._take(event)
            self._whole = True

    def _take(self, holder: dict) -> None:
        if isinstance(holder.get("usage"), dict):
            self.usage.update({k: v for k, v in holder["usage"].items() if v is not None})
        if isinstance(holder.get("model"), str):
            self.model = holder["model"]

    def end(self) -> dict:
        """The usage. An answer cut short has no last count: its length says about how much was written, and its time
        when it wrote what it doesn't show (its thinking)."""
        if not self.streamed:
            try:
                whole = json.loads(self._rest)
            except ValueError:  # quiet: an answer cut short; the agent sees that itself
                whole = None
            if isinstance(whole, dict):
                self._take(whole)
                self._whole = True
        if not self._whole:
            self.usage["output_tokens"] = max(self.usage.get("output_tokens") or 0, self._letters // 3,
                                              int((time.monotonic() - self._began) * A_SECOND))
            self.usage.setdefault("input_tokens", self._size // BYTES_A_TOKEN)
        return self.usage


def allowed(method: str, target: str) -> bool:
    path, _, query = target.partition("?")
    return ((method, path) in ROUTES or (method == "GET" and MODEL_PAGE.fullmatch(path) is not None)) \
        and QUERY.fullmatch(query) is not None


PASSED_ON = ("content-type", "accept", "user-agent", "x-app")
PASSED_PARTS = ("anthropic-", "x-claude-code-", "x-stainless-")
NOT_BACK = {"connection", "keep-alive", "transfer-encoding", "content-length", "set-cookie", "server", "date",
            "alt-svc", "strict-transport-security"}


def headers_for(given, key: str) -> dict[str, str]:
    """What goes to the API: the agent's own headers that it needs, never its pass, and the key."""
    out = {k: v for k, v in given.items()
           if k.lower() in PASSED_ON or k.lower().startswith(PASSED_PARTS)}
    return {**out, "x-api-key": key, "accept-encoding": "identity"}


def _connect() -> http.client.HTTPConnection:
    """Always the same place, over checked TLS. http.client follows no redirect."""
    return http.client.HTTPSConnection(HOST, timeout=ANSWER)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "hpc-hub", ""
    timeout = IDLE

    def __init__(self, conn: socket.socket, find: Callable[[str], Pass | None], key: Callable[[], str],
                 left: Callable[[Pass], object]):
        self.find, self.key, self.left = find, key, left
        super().__init__(conn, ("agent", 0), None)  # type: ignore[arg-type]

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - the base class's name
        """Nothing by itself: a request's line goes in no log."""

    def do_HEAD(self) -> None:
        """Claude asks whether anybody is here before its first request."""
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        self._answer()

    def do_POST(self) -> None:
        self._answer()

    def do_DELETE(self) -> None:
        """The tab's own program says that the tab has ended (key_relay.HOLDER): its pass goes."""
        try:
            p = self._pass()
            if self.path != "/tab":
                raise Refused(403, "permission_error", str(t("backend.agentKey.notAllowed")))
        except Refused as e:
            self._refuse(e)
            return
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()
        self.left(p)

    def _pass(self) -> Pass:
        given = self.headers.get("authorization", "")
        token = given[7:].strip() if given.lower().startswith("bearer ") else self.headers.get("x-api-key", "")
        found = self.find(token) if token else None
        if not found:
            raise Refused(403, "permission_error", str(t("backend.agentKey.noPass")))
        return found

    def _body(self) -> bytes:
        if self.command == "GET":
            return b""
        size = self.headers.get("content-length", "")
        if not size.isascii() or not size.isdigit():
            raise Refused(411, "invalid_request_error", "Content-Length is missing")
        if int(size) > MAX_BODY:
            raise Refused(413, "request_too_large", "The request is over 32 MB")
        return self.rfile.read(int(size))

    def _answer(self) -> None:
        try:
            p = self._pass()
            if not allowed(self.command, self.path):
                applog.note(f"agent key: {p.tab} asked for an address that isn't allowed: refused")
                raise Refused(403, "permission_error", str(t("backend.agentKey.notAllowed")))
            body = self._body()
            counts = self.command == "POST" and self.path.partition("?")[0] == "/v1/messages"
            ask = self._read(body) if self.command == "POST" else {}
            key = self.key()
            if not key:
                raise Refused(403, "permission_error", str(t("backend.agentKey.noKey")))
            place = p.begin(str(ask.get("model") or "") if counts else CHEAPEST, len(body) if counts else 0)
        except Refused as e:
            self._refuse(e)
            return
        spent = 0.0
        try:
            spent = self._forward(p, body, ask, key, counts)
        finally:
            p.done(place, spent)

    @staticmethod
    def _read(body: bytes) -> dict:
        try:
            ask = json.loads(body)
        except ValueError:
            ask = None
        if not isinstance(ask, dict):
            raise Refused(400, "invalid_request_error", "The request is not JSON")
        return ask

    def _forward(self, p: Pass, body: bytes, ask: dict, key: str, counts: bool) -> float:
        api, began = _connect(), time.monotonic()
        try:
            try:
                api.request(self.command, self.path, body or None, headers_for(self.headers, key))
                answer = api.getresponse()
            except (OSError, http.client.HTTPException) as e:
                applog.note(f"agent key: {HOST} couldn't be reached: {type(e).__name__}")
                self._refuse(Refused(503, "api_error", str(t("backend.agentKey.noAnswer"))))
                return 0.0
            if answer.status in (401, 403) and b"authentication_error" in (why := answer.read(65536)):
                applog.note(f"agent key: {HOST} refused the saved key ({answer.status}, {len(why)} bytes)")
                self._refuse(Refused(403, "permission_error", str(t("backend.agentKey.keyRefused"))))
                return 0.0
            if answer.status in (401, 403):
                self._back(answer, [why])
                return 0.0
            streamed = "text/event-stream" in (answer.getheader("content-type") or "")
            usage = Usage(streamed, str(ask.get("model") or ""), len(body), began)
            try:
                self._back(answer, self._pieces(answer, p, usage if counts and answer.status == 200 else None))
            finally:
                used = usage.end() if counts and answer.status == 200 else {}
            return cost(usage.model, used, ask.get("inference_geo") == "us")
        finally:
            api.close()

    @staticmethod
    def _pieces(answer: http.client.HTTPResponse, p: Pass, usage: Usage | None):
        while data := answer.read1(65536):
            if usage:
                usage.feed(data)
            yield data
            if p.stopped:  # you pressed Stop, or disconnected: the rest isn't asked for
                raise ConnectionAbortedError("stopped")

    def _back(self, answer: http.client.HTTPResponse, pieces) -> None:
        try:
            self.send_response(answer.status)
            for name, value in answer.getheaders():
                if name.lower() not in NOT_BACK:
                    # a value may go over several lines in HTTP/1.1; here each header is one line
                    self.send_header(*(x.replace("\r", "").replace("\n", "") for x in (name, value)))
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for data in filter(None, pieces):  # an empty one would end the answer
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.write(b"0\r\n\r\n")
        except (OSError, http.client.HTTPException):  # quiet: you pressed Esc, or the way there ended; it is closed
            self.close_connection = True

    def _refuse(self, e: Refused) -> None:
        body = json.dumps({"type": "error", "error": {"type": e.kind, "message": str(e)}}).encode()
        self.close_connection = True
        try:
            self.send_response(e.status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            if e.status == 403:
                self.send_header("x-should-retry", "false")
            if e.after:
                self.send_header("Retry-After", str(e.after))
            self.end_headers()
            self.wfile.write(body)
        except OSError:  # quiet: the agent is gone already
            pass


def serve(conn: socket.socket, find: Callable[[str], Pass | None], key: Callable[[], str],
          left: Callable[[Pass], object] = lambda p: None) -> None:
    """One connection of an agent, until it closes. left: told when the tab of a pass has ended."""
    try:
        Handler(conn, find, key, left)
        conn.shutdown(socket.SHUT_WR)
        conn.settimeout(5)
        while conn.recv(65536):  # the rest of a request that was refused, or the answer could be lost with it
            pass
    except OSError:  # quiet: the agent closed it, or its tab ended
        pass


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())
