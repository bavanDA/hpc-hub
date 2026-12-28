import secrets
import subprocess
import threading
import time

from ....core import applog, remote
from ....core.text import message, t
from ....latex import pdfdiff
from ...hub import hub
from ...server import method
from .build import BUILD_SECONDS, STOP_SECONDS, where_built


@method("latex.git_pdf")
def git_pdf(cluster: str, folder: str, main: str, version: str = "", against: str | None = None) -> dict:
    """The PDF of a version ("" = the files now), or with against latexdiff's red and blue from against to version.
    {path} when it is kept already, else {id} and a `latex-git-pdf` event at the end. Both with a note when files were
    left out of the PDF, for the app to show beside it."""
    s = hub().connected(cluster)
    jid = secrets.token_hex(6)
    p = pdfdiff.plan(s.ssh, folder, main, version, against, s.cfg.latex, jid)
    if p["cached"]:
        return {"path": p["pdf"], **({"note": p["note"]} if p["note"] else {})}
    command, started = where_built(cluster, p["script"]), time.monotonic()

    def run():
        path, note = p["pdf"], p["note"]
        try:
            # on the login node, as the stop below: ssh.run's machine can change while the build runs
            res = s.ssh.on_login(remote.stoppable(command, jid), timeout=BUILD_SECONDS)
            ok = res.returncode == 0
            said = res.stdout + res.stderr
            if p["part"] and pdfdiff.CHANGED in said:
                path = p["part"]
                note = t("backend.latex.versionPdf.madeWithout" if pdfdiff.LEFT_OUT in said
                         else "backend.latex.versionPdf.changedMeanwhile")
            error = "" if ok else pdfdiff.explain(res.returncode, res.stdout + res.stderr, s.cfg.name,
                                                  against is not None)
        except Exception as e:  # noqa: BLE001 (it goes to the app as the build's end)
            ok, error = False, message(e)
            if isinstance(e, subprocess.TimeoutExpired):  # its own message is the whole script
                error = t("backend.latex.versionPdf.tooLong", minutes=BUILD_SECONDS // 60)
            try:  # it took too long: end it on the cluster too, then its throwaway folder, which a KILL leaves
                if s.ssh.on_login(remote.stop_script(jid), timeout=STOP_SECONDS).returncode:
                    raise RuntimeError("some of it is left")
                s.ssh.on_login(p["clean"], timeout=60)
            except Exception as why:  # noqa: BLE001 - not connected any more; the next one clears the folder
                applog.note(f"latex: the PDF of a version of {main} may still be built on the cluster: {why}")
        hub().emit("latex-git-pdf", {"id": jid, "cluster": cluster, "folder": folder, "ok": ok,
                                     "path": path if ok else "", "error": error, "note": note if ok else "",
                                     "seconds": round(time.monotonic() - started, 1)})
    threading.Thread(target=run, daemon=True, name=f"git-pdf-{jid}").start()
    return {"id": jid}
