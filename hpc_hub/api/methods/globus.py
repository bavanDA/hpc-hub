"""Globus: sign-in, each cluster's collection, browsing, transfers. Tokens stay in the keyring; the PKCE verifier
of a sign-in in progress stays here, the UI only gets an id for it."""

import posixpath
import secrets
import threading
import time

from ...core import applog, config
from ...core.text import message, t, tn
from ...files import place, remote_fs
from ...globus import api as globus
from ...globus import personal, signin
from ..hub import hub
from ..server import method

LOGIN_SECONDS = 1800
ACTIVE = ("ACTIVE", "INACTIVE")

_lock = threading.Lock()
_client: globus.Globus | None = None
_logins: dict[str, tuple[str, float]] = {}  # login id: (PKCE verifier, when it started)
_wants: dict[str, globus.NeedsSignIn] = {}  # cluster id: what its collection wants before it lists files
_checked: set[str] = set()  # client ids whose collections were checked this run


def _app() -> config.AppSettings:
    return config.load_app(config.APP_FILE)


def client() -> globus.Globus:
    """The Globus client for the saved client id, kept while the id stays the same."""
    global _client
    cid = _app().globus_client_id
    if not cid:
        raise globus.GlobusError(t("backend.globus.setUpFirst"))
    with _lock:
        if _client is None or _client.client_id != cid:
            _client = globus.Globus(cid)
        return _client


def note_want(cluster_id: str, err: globus.NeedsSignIn) -> None:
    """Remember a collection's sign-in / consent requirement so consent_url() targets the right domain/scope."""
    _wants[cluster_id] = err


def named_path(gc: globus.Globus, cluster_id: str, collection: str, path: str) -> str:
    """gc.path_for, and a sign-in the collection wants is remembered for its own cluster (the source's or the
    destination's), so signing in asks for the right one."""
    try:
        return gc.path_for(collection, path)
    except globus.NeedsSignIn as e:
        if cluster_id:
            note_want(cluster_id, e)
        raise


NAMED = 5  # how many names the note lists; the rest are counted
NOTE_SECONDS = 20.0  # for the whole look, however slowly Globus answers


def left_note(gc: globus.Globus, collection: str, path: str, skip: list[str] | None = None) -> str:
    """What to say after a copy of the folder path (the collection's name for it) about the links, pipes and the like
    directly in it, which Globus doesn't copy; "" for none. The copy is done: nothing here raises, and it takes no
    longer than NOTE_SECONDS."""
    name = remote_fs.shown_name(posixpath.basename(path.rstrip("/")))
    got: list[tuple[list[str], list[str]]] = []
    why = [f"no answer in {NOTE_SECONDS:g} seconds"]

    def look() -> None:
        try:
            got.append(gc.not_copied(collection, path, skip))
        except Exception as e:  # noqa: BLE001 - only the note is missing then, and the log says why
            why[0] = message(e)
    looking = threading.Thread(target=look, daemon=True, name="globus-note")
    looking.start()
    looking.join(NOTE_SECONDS)
    if not got:
        applog.note(f"globus: the copy of {path!r} is done, but what stayed behind couldn't be listed: {why[0]}")
        return t("backend.files.linksNotChecked", name=name)
    links, others = got[0]
    left = links + others
    if not left:
        return ""
    shown = ", ".join(remote_fs.shown_name(n) for n in left[:NAMED])
    if len(left) > NAMED:
        shown = tn("backend.files.andMore", len(left) - NAMED, names=shown)
    return tn("backend.files.globusOthers" if others else "backend.files.globusLinks", len(left), name=name,
              links=shown)


def more_note(links: str, gc: globus.Globus, collection: str, source: str, skip: list[str] | None) -> str:
    """What to say instead of links once Globus has listed the copied folder (source: the collection's name for it);
    "" when links stays as it is. links: what the cluster's own look said already, which finds them at any depth; Globus
    lists only what is directly inside, also the pipes and the like."""
    left = left_note(gc, collection, source, skip)
    unknown, found = "backend.files.linksNotChecked", "backend.files.globusLinks"
    if not (links and left):
        return left
    if left.key == unknown or (links.key, left.key) == (found, found):
        return ""  # it says as much, or more
    return t("backend.files.bothNotes", first=links, second=left)


def _cluster(cid: str) -> config.ClusterConfig:
    for c in hub().clusters:
        if c.id == cid:
            return c
    raise ValueError(t("backend.globus.noCluster", id=cid))


def _collection_of(cid: str) -> str:
    c = _cluster(cid)
    if not c.globus.collection_id:
        raise globus.GlobusError(t("backend.globus.pickCollectionFor", cluster=c.name))
    return c.globus.collection_id


def _want_json(cid: str, w: globus.NeedsSignIn) -> dict:
    c = _cluster(cid)
    domains = w.domains if isinstance(w, globus.SessionRequired) else []
    return {"cluster": cid, "name": c.name, "collection": c.globus.collection_name,
            "kind": "domain" if domains else "consent", "domains": domains, "message": message(w)}


_kinds: dict[str, str] = {}  # collection id -> kind, asked once per run


def _kind(collection_id: str) -> str:
    if collection_id and collection_id not in _kinds:
        try:
            _kinds[collection_id] = client().collection(collection_id).kind
        except globus.GlobusError:  # quiet: only a label; asked again next time
            return ""
    return _kinds.get(collection_id, "")


def _status(signed_in: bool | None = None) -> dict:
    cid = _app().globus_client_id
    if signed_in is None:
        signed_in = bool(cid) and client().logged_in
    return {"client_id": cid, "signed_in": signed_in,
            "clusters": [{"id": c.id, "name": c.name, "collection_id": c.globus.collection_id,
                          "collection_name": c.globus.collection_name,
                          "personal": signed_in and _personal(c)}
                         for c in hub().clusters],
            "wants": [_want_json(k, w) for k, w in list(_wants.items())]}


@method("globus.status")
def status() -> dict:
    """Client id, signed in or not, each cluster's collection, and what collections want first."""
    return _status()


@method("globus.set_client")
def set_client(id: str) -> dict:
    app = _app()
    app.globus_client_id = id.strip()
    config.save_app(app, config.APP_FILE)
    _wants.clear()
    return _status()


def _start_login(scope: str, fresh: bool, domain: str = "", what: str = "") -> dict:
    now = time.time()
    for k in [k for k, (_v, at) in list(_logins.items()) if now - at > LOGIN_SECONDS]:
        _logins.pop(k, None)
    verifier, challenge = signin.pkce()
    lid = secrets.token_hex(8)
    _logins[lid] = (verifier, now)
    return {"id": lid, "url": signin.authorize_url(client().client_id, challenge, scope, fresh, domain),
            "fresh": fresh, "domain": domain, "what": what}


@method("globus.login_url")
def login_url() -> dict:
    """A fresh sign-in page for the plain transfer permission."""
    return _start_login(signin.TRANSFER_SCOPE, True)


@method("globus.consent_url")
def consent_url(cluster: str = "") -> dict:
    """One page for every collection's wishes: the permissions merged, and an account from a domain if one asks.
    cluster: when clicked from a specific cluster pane, prefer that cluster's required domain so another cluster
    (e.g. ACCESS/NCSA) never hijacks a Yale sign-in. Already signed in: only Allow, unless a domain asks."""
    wants = list(_wants.items())  # panes add to it from other threads
    picked = _wants.get(cluster) if cluster else None
    if isinstance(picked, globus.SessionRequired) and picked.domains:
        domain = picked.domains[0]
        names = [_cluster(k).name for k, w in wants
                 if isinstance(w, globus.SessionRequired) and domain in w.domains] or [_cluster(cluster).name]
    else:
        domain = next((w.domains[0] for _k, w in wants if isinstance(w, globus.SessionRequired) and w.domains), "")
        kind = globus.SessionRequired if domain else globus.ConsentRequired
        names = [_cluster(k).name for k, w in wants
                 if isinstance(w, kind) and (not domain or domain in getattr(w, "domains", ()))]
    scope = signin.merge_scopes([s for _k, w in wants if isinstance(w, globus.ConsentRequired)
                                 for s in w.scopes])
    return _start_login(scope, not client().logged_in or bool(domain), domain, _and(names))


def _and(names: list[str]) -> str:
    """"Wulver and Expanse" (the and from the words file); "" for none."""
    if not names:
        return ""
    out = names[-1]
    for name in reversed(names[:-1]):
        out = t("backend.globus.and", first=name, rest=out)
    return out


@method("globus.finish_login")
def finish_login(login_id: str, code: str) -> dict:
    """code: what Globus showed, or the whole page address it was on."""
    if login_id not in _logins:
        raise globus.GlobusError(t("backend.globus.signInExpired"))
    clean = signin.pasted_code(code)
    if not clean:
        raise globus.GlobusError(t("backend.globus.notACode"))
    try:
        client().finish_login(clean, _logins[login_id][0])
    except globus.GlobusError as e:
        raise globus.GlobusError(t("backend.globus.notAccepted", error=message(e))) from e
    _logins.pop(login_id, None)
    _wants.clear()  # check() asks again; anything left (a second domain) shows again
    return _status(True)


@method("globus.logout")
def logout() -> dict:
    client().logout()
    _wants.clear()
    return _status(False)


def _use(c: config.ClusterConfig, found: globus.Collection | None) -> None:
    c.globus.collection_id, c.globus.collection_name = (found.id, found.name) if found else ("", "")


@method("globus.check")
def check() -> dict:
    """Find missing collections (once a run), then ask each what it wants before it lists files.
    changes: clusters whose collection changed, for a message (collection "" when none was found)."""
    g = client()
    changes = []
    if g.client_id not in _checked:
        found = globus.check_collections(g, hub().clusters)
        _checked.add(g.client_id)
        for c in hub().clusters:
            if c.id in found:
                old = c.globus.collection_id
                _use(c, found[c.id])
                if not (found[c.id] and found[c.id].id == old):
                    changes.append({"cluster": c.id, "name": c.name, "collection": c.globus.collection_name})
        if found:
            hub().save_clusters()
    for c in hub().clusters:
        if c.globus.collection_id:
            w = g.needs(c.globus.collection_id)
            if w:
                _wants[c.id] = w
            else:
                _wants.pop(c.id, None)
    return {"changes": changes, **_status(True)}


@method("globus.collections")
def collections(cluster: str, query: str = "") -> dict:
    """Collections matching query (default: the cluster's own name), best first; best marks the clear match."""
    c, g = _cluster(cluster), client()
    words, domain = globus.cluster_words(c.name, c.host)
    query = query.strip() or (words or [c.name])[0]
    found = g.search(query) + g.search(query, mine=True)
    top = globus.best(found, words, domain)
    best_id = top.id if top else ""
    return {"query": query, "results": [
        {"id": x.id, "name": x.name, "owner": x.owner, "kind": x.kind, "mine": x.mine, "best": x.id == best_id}
        for x in globus.ranked(found, words, domain)]}


@method("globus.set_collection")
def set_collection(cluster: str, id: str, name: str = "") -> dict:
    c = _cluster(cluster)
    c.globus.collection_id = id
    c.globus.collection_name = name or (client().collection(id).name if id else "")
    hub().save_clusters()
    _wants.pop(cluster, None)
    return _status()


@method("globus.ls")
def ls(cluster: str, path: str = "") -> dict:
    """A folder of the cluster's collection. state: ok, none (no collection), consent or domain (sign-in wanted),
    offline (Globus Connect Personal is not running there), hidden (it runs, but doesn't share that folder)."""
    c = _cluster(cluster)
    base = {"cluster": cluster, "collection": c.globus.collection_name, "path": path, "items": []}
    if not c.globus.collection_id:
        return {**base, "state": "none"}
    try:
        target, items = client().ls(c.globus.collection_id, path)
    except globus.NeedsSignIn as e:  # quiet: the page asks you to sign in
        _wants[cluster] = e
        return {**base, "state": "domain" if isinstance(e, globus.SessionRequired) else "consent",
                "want": _want_json(cluster, e)}
    except globus.GlobusError as e:
        if personal.offline(str(e)):
            return {**base, "state": "offline"}
        if personal.denied(str(e)) and _personal(c):
            return {**base, "state": "hidden"}
        raise
    return {**base, "state": "ok", "path": target,
            "items": [{"name": i.name, "is_dir": i.is_dir, "size": i.size, "modified": i.modified} for i in items]}


def _personal(c) -> bool:
    return _kind(c.globus.collection_id) == "GCP_mapped_collection"


@method("globus.mkdir")
def mkdir(cluster: str, path: str) -> None:
    client().mkdir(_collection_of(cluster), path)


def names_there(c: globus.Globus, collection: str, folder: str) -> dict[str, bool]:
    """What Globus sees in folder, True for a folder; nothing when folder isn't there yet."""
    try:
        return {i.name: i.is_dir for i in c.ls(collection, folder)[1]}
    except globus.NeedsSignIn:
        raise
    except globus.GlobusError as e:
        if "not found" in str(e).lower() or "no such file" in str(e).lower():  # Globus makes it on the way
            return {}
        raise


def settle(c: globus.Globus, collection: str, path: str, is_dir: bool, answer: str) -> place.Spot:
    """place.settle through Globus, for a cluster there is no login to."""
    folder, name = posixpath.split(path.rstrip("/"))
    there = names_there(c, collection, folder or "/")

    def free() -> str:
        stem, ext = (name, "") if is_dir else posixpath.splitext(name)
        n = 1
        while f"{stem} ({n}){ext}" in there:
            n += 1
        return f"{stem} ({n}){ext}"
    return place.decide(name, is_dir, answer, place.There(name, there[name]) if name in there else None, free)


@method("globus.taken")
def taken(cluster: str, folder: str, names: list[str]) -> list[dict]:
    """Which of names are in a collection's folder already, to ask before a transfer (as files.taken)."""
    there = names_there(client(), _collection_of(cluster), folder)
    return [{"name": n, "folder": there[n]} for n in names if n in there]


@method("globus.transfer")
def transfer(src_cluster: str, src_path: str, dst_cluster: str, dst_path: str, recursive: bool = False,
             exists: str = "") -> dict:
    """Hand a copy to Globus; it runs there, so the app or laptop may close. exists: replace, keep (both) or skip
    when dst_path is taken; without one it is refused. task_id is "" when it was skipped."""
    src, dst = _collection_of(src_cluster), _collection_of(dst_cluster)
    name = posixpath.basename(src_path.rstrip("/")) or src_path
    spot = settle(client(), dst, dst_path, recursive, exists)
    if spot.skipped:
        return {"task_id": ""}
    to = posixpath.join(posixpath.dirname(dst_path.rstrip("/")), spot.name)
    return {"task_id": client().submit(src, src_path, dst, to, f"HPC Hub {name}", recursive,
                                       sync_level=globus.SYNC[spot.answer])}


def _task_json(t: dict) -> dict:
    info = globus.task_info(t)
    return {"task_id": t.get("task_id", ""), "label": t.get("label") or t.get("task_id", ""),
            "status": info.status, "nice_status": t.get("nice_status") or "", "problem": info.problem,
            "source": t.get("source_endpoint_display_name") or "?",
            "destination": t.get("destination_endpoint_display_name") or "?",
            "bytes": info.bytes, "files_done": info.files_done, "files": info.files, "rate": info.rate,
            "request_time": (t.get("request_time") or "")[:16].replace("T", " "),
            "active": info.status in ACTIVE, "cancelled": info.cancelled}


@method("globus.tasks")
def tasks() -> list[dict]:
    """Recent transfers, newest first."""
    return [_task_json(t) for t in client().tasks()]


@method("globus.cancel")
def cancel(task_id: str) -> None:
    client().cancel(task_id)


@method("globus.start_personal", slow=True)
def start_personal(cluster: str, restart: bool = False) -> None:
    """Your own collection (Wulver): start Globus Connect Personal on the login node, sharing your storage; restart:
    stop it first even when it runs with those folders."""
    s = hub().connected(cluster)
    folders = [p.path for p in remote_fs.storage(remote_fs.places(s.ssh)) if p.kind != "home"]
    res = s.ssh.on_login(personal.start_command(folders, restart), timeout=90)  # outlasts any job
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or t("backend.globus.couldNotStart"))
