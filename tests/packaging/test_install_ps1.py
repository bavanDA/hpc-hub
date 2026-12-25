"""packaging/install.ps1 run by Windows' own PowerShell, with stand-ins for GitHub and the setup."""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "packaging" / "install.ps1"
NAME = "HPC-Hub_9.9.9_windows_x64-setup.exe"

# functions go before cmdlets of the same name, so the script never reaches GitHub or starts a program
STAND_INS = r"""
function Invoke-RestMethod { param($Uri, $Headers)
    [pscustomobject]@{ tag_name = 'v9.9.9'; assets = @(
        [pscustomobject]@{ name = '%(name)s'; browser_download_url = 'setup' },
        [pscustomobject]@{ name = 'SHA256SUMS.txt'; browser_download_url = 'sums' }) } }
function Invoke-WebRequest { param($Uri, $OutFile, [switch]$UseBasicParsing)
    if ($Uri -eq 'setup') { [IO.File]::WriteAllText($OutFile, 'the setup') }
    else { [pscustomobject]@{ Content = '%(sum)s  %(name)s' } } }
function Get-Process { }
function Get-ItemProperty { }
function Start-Process { param($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru)
    Write-Host "started, there: $([IO.File]::Exists($FilePath))"
    [pscustomobject]@{ ExitCode = %(code)d } }
"""


def short_path(folder):
    import ctypes
    out = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(folder), out, 1024)
    return out.value


def install(tmp_path, temp, code=0, content=b"the setup"):
    script = tmp_path / "run.ps1"
    stand_ins = STAND_INS % {"name": NAME, "sum": hashlib.sha256(content).hexdigest(), "code": code}
    script.write_text(stand_ins + SCRIPT.read_text(encoding="utf-8"), encoding="utf-8-sig")
    # PowerShell 7 hands its own modules down, and Windows PowerShell then misses commands such as Get-FileHash
    env = {k: v for k, v in os.environ.items() if not k.startswith("HPCHUB_") and k.upper() != "PSMODULEPATH"}
    env.update(TEMP=str(temp), TMP=str(temp), HPCHUB_LOCALAPPDATA=str(tmp_path / "local"))
    res = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                         env=env, capture_output=True, text=True, timeout=120)
    return "".join((res.stdout + res.stderr).split())  # PowerShell breaks its errors anywhere


@pytest.fixture
def temp(tmp_path):
    """A temporary folder as Windows names it for a user called "My PC": C:\\Users\\MYPC~1\\... Only the user's own
    folder has its short name: with every part short, or none, Remove-Item works."""
    home = tmp_path / "My PC folder"
    (home / "Temp").mkdir(parents=True)
    short = Path(short_path(home)).name
    if "~" not in short:
        pytest.skip("this drive makes no short names")
    return Path(os.path.realpath(tmp_path)) / short / "Temp"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_a_user_name_with_a_space_installs_to_the_end(tmp_path, temp):
    said = install(tmp_path, temp)
    assert "started,there:True" in said and "HPCHub9.9.9isinstalled." in said, said
    assert "Remove-Item" not in said and not list(temp.iterdir()), said


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
def test_a_user_name_with_a_space_sees_why_it_was_not_installed(tmp_path, temp):
    said = install(tmp_path, temp, code=5)
    assert "stoppedwithcode5" in said and "isinstalled." not in said, said
    said = install(tmp_path, temp, content=b"another file")
    assert "matchtherelease'schecksum" in said and "started" not in said, said
    assert not list(temp.iterdir())
