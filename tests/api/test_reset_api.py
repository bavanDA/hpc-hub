"""Reset and Uninstall as the window asks for them (hpc_hub/api/methods/reset.py): what needs permission first, then
the removal, and the logins only once the window has gone. Stand-ins for the helper, the keyring and the remover: nothing
here removes anything real."""

import threading
from types import SimpleNamespace

import pytest

from hpc_hub.api import hub
from hpc_hub.api.methods import reset as methods
from hpc_hub.connect import vpn_helper
from hpc_hub.core import config, reset
from hpc_hub.core.text import t


class Remover:
    """The process after_quit leaves behind: None while it waits for the app to quit."""
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = -15


@pytest.fixture
def hpc_hub(tmp_path, monkeypatch):
    """Made-up folders and logins; `did` lists what was started or forgotten, `answer` is the permission prompt's."""
    it = SimpleNamespace(did=[], answer=(0, ""), removers=[], folder=tmp_path / "hpc-hub")
    it.folder.mkdir()
    monkeypatch.setattr(hub, "hub", lambda: SimpleNamespace(clusters=[SimpleNamespace(id="wulver")]))
    monkeypatch.setattr(config, "load", lambda: [])
    monkeypatch.setattr(vpn_helper, "needs_helper", lambda: True)
    monkeypatch.setattr(vpn_helper, "installed_version", lambda *a: "4")
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: it.did.append(args[0]) or it.answer)
    monkeypatch.setattr(reset, "places", lambda: [it.folder])
    monkeypatch.setattr(reset, "uninstall_step", lambda: ([], ["/x/uninstall.exe"]))
    monkeypatch.setattr(reset, "forget_logins", lambda ids: it.did.append(("forgot", ids)) or 1)

    def after_quit(paths, then):
        it.did.append(("remover", paths, then))
        it.removers.append(Remover())
        return it.removers[-1]

    monkeypatch.setattr(reset, "after_quit", after_quit)
    methods.remove_stop()
    yield it
    methods.remove_stop()


def test_uninstall_removes_in_steps_and_forgets_the_logins_only_once_the_window_is_gone(hpc_hub):
    ready = methods.uninstall(erase=True)["ready"]
    assert hpc_hub.did == ["uninstall"], "only the helper, until the window says it still waits"
    methods.remove(ready)
    assert hpc_hub.did[1:] == [("remover", [hpc_hub.folder], ["/x/uninstall.exe"])]
    methods.window_gone()
    assert hpc_hub.did[2:] == [("forgot", ["wulver"])]
    methods.window_gone()
    assert len(hpc_hub.did) == 3


@pytest.mark.parametrize("installed", [True, False], ids=["the helper", "a stopped setup's files"])
@pytest.mark.parametrize(("answer", "key"), [
    ((vpn_helper.CANCELLED, ""), "uninstallDeclined"), ((-128, "User canceled. (-128)"), "uninstallDeclined"),
    ((vpn_helper.TIMED_OUT, "not finished"), "uninstallLate"), ((vpn_helper.STILL_RUNS, "still runs"), None)])
def test_a_no_or_no_answer_at_the_prompt_stops_the_uninstall(hpc_hub, monkeypatch, installed, answer, key):
    if not installed:
        monkeypatch.setattr(vpn_helper, "installed_version", lambda *a: None)
        monkeypatch.setattr(vpn_helper, "setups_left", lambda: ["one"])
    hpc_hub.answer = answer
    with pytest.raises(reset.ResetError) as e:
        methods.uninstall(erase=True)
    assert str(e.value) == t(f"backend.core.{key}" if key else "backend.vpn.helperStillRuns")
    methods.window_gone()
    assert hpc_hub.did == ["uninstall" if installed else "clean"], "nothing was removed or forgotten"


def test_a_helper_that_fails_to_go_doesnt_keep_hpc_hub_installed(hpc_hub):
    hpc_hub.answer = (1, "launchctl bootout failed")
    said = methods.uninstall(erase=True)
    assert "launchctl bootout failed" in said["notes"][0]
    methods.remove(said["ready"])
    assert hpc_hub.did[-1][0] == "remover"


def test_an_answer_after_the_window_gave_up_removes_nothing(hpc_hub, monkeypatch):
    """The window's wait ends while the prompt is open: it says so and calls remove_stop. The Yes comes later."""
    asked, answered = threading.Event(), threading.Event()
    monkeypatch.setattr(vpn_helper, "run_elevated", lambda args: (asked.set(), answered.wait(10), (0, ""))[2])
    late = []
    call = threading.Thread(target=lambda: late.append(methods.uninstall(erase=True)))
    call.start()
    assert asked.wait(10)
    methods.remove_stop()
    answered.set()
    call.join(10)
    methods.window_gone()
    assert late and hpc_hub.did == []


def test_a_window_that_gave_up_on_the_removal_stops_it(hpc_hub):
    ready = methods.uninstall(erase=True)["ready"]
    methods.remove(ready)
    methods.remove_stop()
    assert hpc_hub.removers[0].code is not None, "the remover was ended"
    methods.window_gone()
    with pytest.raises(reset.ResetError):  # handled only after the stop
        methods.remove(ready)
    assert [d for d in hpc_hub.did if d[0] == "forgot"] == [] and len(hpc_hub.removers) == 1


def test_logins_stay_when_the_remover_gave_up_because_the_app_was_open(hpc_hub):
    methods.remove(methods.uninstall(erase=True)["ready"])
    hpc_hub.removers[0].code = reset.STILL_OPEN  # and hours later the app is closed
    methods.window_gone()
    assert not [d for d in hpc_hub.did if d[0] == "forgot"]


def test_uninstall_that_keeps_your_data_forgets_nothing(hpc_hub):
    methods.remove(methods.uninstall(erase=False)["ready"])
    methods.window_gone()
    assert hpc_hub.did == ["uninstall", ("remover", [], ["/x/uninstall.exe"])]


def test_reset_goes_the_same_way(hpc_hub):
    ready = methods.reset_app()["ready"]
    assert hpc_hub.did == []
    methods.remove(ready)
    assert hpc_hub.did == [("remover", [hpc_hub.folder], [])]
    methods.window_gone()
    assert hpc_hub.did[1:] == [("forgot", ["wulver"])]


def test_an_uninstall_that_cant_remove_the_app_asks_for_nothing(hpc_hub, monkeypatch):
    def cant():
        raise reset.ResetError("no uninstaller")

    monkeypatch.setattr(reset, "uninstall_step", cant)
    with pytest.raises(reset.ResetError, match="no uninstaller"):
        methods.uninstall()
    assert hpc_hub.did == []


def test_the_backend_forgets_them_when_the_window_is_gone():
    from pathlib import Path
    main = (Path(__file__).resolve().parents[2] / "hpc_hub" / "api" / "__main__.py").read_text(encoding="utf-8")
    assert "server.on_close.append(window_gone)" in main
    assert main.index("on_close.append(window_gone)") < main.index("server.serve(window)")
