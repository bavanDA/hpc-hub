"""The Windows installer's hook (app/src-tauri/windows/hooks.nsh): HPC Hub's programs still running from the install
folder are stopped before files are copied (2026-11-23: "Error opening file for writing: ...hpc-hub-backend.exe",
and Ignore left the old backend in place). Tried on Windows 11 with a folder named O'Hub test: the copy in it was
stopped and replaced, one in another folder kept running."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TAURI = ROOT / "app" / "src-tauri"


def hook() -> str:
    conf = json.loads((TAURI / "tauri.conf.json").read_text(encoding="utf-8"))
    path = TAURI / conf["bundle"]["windows"]["nsis"]["installerHooks"]
    return path.read_text(encoding="utf-8")


def macro(name: str) -> str:
    text = hook()
    start = text.index(f"!macro {name}")
    return text[start:text.index("!macroend", start)]


def test_the_installer_runs_the_hook_before_copying():
    text = macro("NSIS_HOOK_PREINSTALL")
    assert text.count("Push $0") == 1 and text.count("Pop $0") == 2  # nsExec's answer, then $0 as it was


def command() -> str:
    text = macro("NSIS_HOOK_PREINSTALL")
    line = text[text.index("nsExec::Exec"):]
    return line[:line.index("\n")]


def test_it_stops_every_program_from_the_install_folder_only():
    """2026-12-03: a list of names kept missing one, and the same tester's updates kept leaving the old backend. Every
    program whose file is in the folder is stopped, whatever its name, again until none is left. Tried in the Windows
    11 VM with a folder named O'Hub inst: a program there with a new name was stopped in under 2 s and its file could
    be replaced; the same program outside the folder kept running."""
    text = command()
    assert "Get-CimInstance Win32_Process" in text and "Get-Process" not in text  # a 32-bit installer sees 64-bit paths
    assert "$$_.ExecutablePath.StartsWith($$d,[StringComparison]::OrdinalIgnoreCase)" in text
    assert "$$_.ProcessId -ne $$PID" in text  # never itself
    assert ".Name -eq" not in text and "-contains $$_.Name" not in text  # no list of names
    assert "for($$i=0;$$p -and $$i -lt 40;$$i++)" in text and "Stop-Process -Id $$_.ProcessId -Force" in text
    assert r"-notmatch '\\vpn\\[0-9a-f]{16}\\'" in text  # leaves legacy lasting VPN copies running across update


def test_it_writes_what_it_found_where_a_report_reads_it():
    from hpc_hub.api.methods import report
    text = command()
    assert "Join-Path $$env:TEMP 'hpc-hub-update.log'" in text
    assert report.UPDATE_LOG == "hpc-hub-update.log"


def test_the_command_fits_in_an_nsis_string():
    """NSIS's standard build cuts strings at 1024 characters: a longer command would run cut short."""
    expanded = command().replace("$$", "$").replace("$SYSDIR", "C:\\Windows\\System32")
    assert len(expanded) < 1000
    assert '"' not in expanded.split('-Command "', 1)[1].rstrip('"`')  # one quoted argument for PowerShell


def test_the_folder_goes_through_the_environment_never_the_command():
    text = macro("NSIS_HOOK_PREINSTALL")
    assert 'SetEnvironmentVariable(t "HPCHUB_INSTDIR", t "$INSTDIR")' in text
    command = text[text.index("nsExec::Exec"):]
    command = command[:command.index("\n")]
    assert "$INSTDIR" not in command and "$$env:HPCHUB_INSTDIR" in command


def test_after_installing_windows_refreshes_its_icon_cache():
    # 2026-12-01: the old icon stayed on the shortcuts and the taskbar pin after the new logo came
    text = macro("NSIS_HOOK_POSTINSTALL")
    assert "shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)" in text  # SHCNE_ASSOCCHANGED
    assert '"$SYSDIR\\ie4uinit.exe" -show' in text
    assert text.count("Push $0") == 1 and text.count("Pop $0") == 2


def test_uninstalling_removes_the_vpn_helper_but_an_update_does_not():
    """2026-12-05, the owner: uninstalling HPC Hub should remove the VPN helper too (a Windows service in Program
    Files that stayed after the app was gone). Only when the helper is there, and never during an update."""
    text = macro("NSIS_HOOK_PREUNINSTALL")
    lines = [line.strip() for line in text.splitlines()]
    at = lines.index("${If} $UpdateMode <> 1")
    # a condition of its own: an update never gets to the next one. The helper, or a folder a stopped setup left
    assert lines[at + 1:at + 3] == [
        '${If} ${FileExists} "$PROGRAMFILES64\\HPC Hub VPN\\hpc-hub-vpn-helper.exe"',
        '${OrIf} ${FileExists} "$PROGRAMFILES64\\HPC Hub VPN setup.*"']
    assert text.count("${If}") == text.count("${EndIf}") == 2
    helper = (ROOT / "app" / "vpn-helper" / "src" / "main.rs").read_text(encoding="utf-8")
    assert 'program_files()?.join("HPC Hub VPN")' in helper  # where the hook looks: Windows' own Program Files


def test_removing_the_helper_runs_only_windows_own_programs_as_admin():
    """The app's folder is one any program running as you can change (a per-user install), so nothing from it runs
    as admin: Windows' cmd.exe (no AutoRun: /d) stops and deletes the service with sc.exe and removes the folder."""
    text = macro("NSIS_HOOK_PREUNINSTALL")
    line = text[text.index("ExecShellWait"):]
    line = line[:line.index("\n")]
    assert line.startswith('ExecShellWait "runas" "$SYSDIR\\cmd.exe" `/d /v:off /s /c "')
    assert "$INSTDIR" not in text
    programs = re.findall(r'"([^"]*\.exe)"', line)
    assert programs and all(p.startswith("$SYSDIR\\") for p in programs), programs
    service = re.search(r'pub const SERVICE: &str = "(\w+)";',
                        (ROOT / "app" / "vpn-helper" / "src" / "windows.rs").read_text(encoding="utf-8")).group(1)
    assert f'"$SYSDIR\\sc.exe" stop {service} >nul & "$SYSDIR\\sc.exe" delete {service} >nul' in line
    assert 'rd /s /q "$PROGRAMFILES64\\HPC Hub VPN"' in line
    # each setup's own folder (HPC Hub VPN setup.<16 characters>) that a stopped one left: an empty one, or one with
    # what a setup puts there
    assert ('for /d %d in ("$PROGRAMFILES64\\HPC Hub VPN setup.????????????????") do @(rd "%d" 2>nul & for %f in '
            '(hpc-hub-vpn-helper.exe sha256.txt) do @if exist "%d\\%f" rd /s /q "%d" 2>nul)') in line
    # % only as a loop's own name (%d, %f, %i), never a pair the environment could fill in
    assert re.sub(r"%[dfi]\b", "", line).count("%") == 0
    assert "|" not in line  # a pipe starts %COMSPEC%, which the user's environment names
    assert len(line.replace("$SYSDIR", "C:\\Windows\\System32").replace("$PROGRAMFILES64", "C:\\Program Files")) < 1000


@pytest.mark.skipif(sys.platform != "win32", reason="runs Windows' cmd.exe")
def test_the_uninstaller_removes_only_folders_a_setup_left(tmp_path):
    """The hook's own line, run by cmd.exe with a temporary folder for Program Files (and no such service here)."""
    text = macro("NSIS_HOOK_PREUNINSTALL")
    line = text[text.index("ExecShellWait"):]
    line = line[line.index("`") + 1:line.rindex("`")]
    system = os.path.join(os.environ["SystemRoot"], "System32")
    assert subprocess.run([system + "\\sc.exe", "query", "HpcHubVpn"], capture_output=True).returncode == 1060
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "hpc-hub-vpn-helper.exe").write_text("x")
    files = tmp_path / "Program Files"
    run = "HPC Hub VPN setup.0123456789abcde"

    def folder(name, *inside):
        (files / name).mkdir(parents=True)
        for f in inside:
            (files / name / f).parent.mkdir(exist_ok=True)
            (files / name / f).write_text("x")

    folder("HPC Hub VPN", "hpc-hub-vpn-helper.exe")
    folder(run + "0")
    folder(run + "1", "hpc-hub-vpn-helper.exe", "sha256.txt", "files\\a.dll")
    folder(run + "2", "sha256.txt")
    folder(run + "3", "something else.txt")
    folder("HPC Hub VPN setup notes", "hpc-hub-vpn-helper.exe")
    folder(run + "0.old", "hpc-hub-vpn-helper.exe")
    folder("Other")
    for link in (files / (run + "4"), files / (run + "1") / "files" / "link"):
        subprocess.run([system + "\\cmd.exe", "/c", "mklink", "/J", str(link), str(outside)], check=True,
                       capture_output=True)
    command = line.replace("$SYSDIR", system).replace("$PROGRAMFILES64", str(files))
    subprocess.run(f'"{system}\\cmd.exe" {command}', capture_output=True, timeout=90)
    left = sorted(p.name for p in files.iterdir())
    assert left == sorted([run + "3", "HPC Hub VPN setup notes", run + "0.old", "Other"])
    assert (outside / "hpc-hub-vpn-helper.exe").exists(), "a link is removed, never followed"
