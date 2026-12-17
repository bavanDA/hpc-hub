from hpc_hub.compute import vscode_job

BANNER = """*
* Visual Studio Code Server
*
"""
LOGIN = BANNER + ("To grant access to the server, please log into https://github.com/login/device "
                  "and use code AB12-CD34\n")
READY = BANNER + """  Visual Studio Code Tunnel v1.123.0

  \x1b[1m➜\x1b[0m  Tunnel:   n0042
  ➜  Open:  https://vscode.dev/tunnel/n0042/home/jdoe

[2026-11-11 21:18:51] info No agent host supervisor running; starting one in the background
"""
INSTALLING = READY + "[2026-11-11 21:20:24] info [rpc.0] Downloading Visual Studio Code server -> /tmp/x.tar.gz\n"
STARTED = INSTALLING + "[2026-11-11 21:20:46] info [rpc.0] Server started\n"


def out(state="", done="", log=""):
    return f"@@state {state}\n@@done {done}\n@@log\n{log}\n@@end\n"


def test_waiting_in_the_queue():
    got = vscode_job.status("42", out("PENDING||Priority|2026-11-12T15:00:00"))
    assert got["phase"] == "queued" and got["reason"] == "Priority" and got["start"] == "2026-11-12T15:00:00"
    assert vscode_job.status("42", out("PENDING||None|N/A"))["start"] == ""


def test_starting_then_github_sign_in():
    assert vscode_job.status("42", out("RUNNING|n0111|None|2026-11-12T15:00:00", log=BANNER))["phase"] == "starting"
    got = vscode_job.status("42", out("RUNNING|n0111|None|x", log=LOGIN))
    assert got["phase"] == "login" and got["node"] == "n0111"
    assert got["device"] == {"url": "https://github.com/login/device", "code": "AB12-CD34"}


def test_ready_then_installing_then_running():
    got = vscode_job.status("42", out("RUNNING|n0111|None|x", log=LOGIN + READY))
    assert got["phase"] == "ready" and got["tunnel"] == "n0042" and got["device"] is None  # signed in by now
    assert got["home"] == "/home/jdoe" and not got["installing"]
    assert vscode_job.status("42", out("RUNNING|n0111|None|x", log=INSTALLING))["installing"]
    got = vscode_job.status("42", out("RUNNING|n0111|None|x", log=STARTED))
    assert not got["installing"] and got["server"]


def test_an_ended_job_says_why_with_its_last_lines():
    log = BANNER + "slurm_script: line 4: /home/jdoe/vscode_cli/code: No such file or directory\n"
    got = vscode_job.status("42", out(done="FAILED|127:0", log=log))
    assert got["phase"] == "ended" and got["state"] == "FAILED"
    assert "No such file or directory" in got["problem"] and got["tail"][-1].endswith("No such file or directory")
    timeout = vscode_job.status("42", out(done="TIMEOUT|0:0", log=STARTED))
    assert timeout["phase"] == "ended" and "time ran out" in timeout["problem"]
    assert timeout["problem"] == "The VS Code job ended. Its time ran out."  # as before
    said = timeout["problem"].wire()  # by key, so the app shows it in its language
    assert said["$t"] == "backend.vscode.ended" and said["v"]["why"]["$t"] == "backend.vscode.why.timeRanOut"
    assert got["problem"].key == "backend.vscode.endedSaid"
    gone = vscode_job.status("42", out(done="WEIRD|0:0"))["problem"]
    assert gone == "The VS Code job ended. It is no longer running."


def test_a_running_job_stuck_on_an_error_says_so():
    log = BANNER + "bash: code: command not found\n"
    got = vscode_job.status("42", out("RUNNING|n0111|None|x", log=log))
    assert got["phase"] == "starting" and "command not found" in got["problem"]


def test_the_command_reads_the_job_and_its_log():
    cmd = vscode_job.status_command("42")
    assert "squeue -h -j 42" in cmd and "sacct" in cmd and "hpc-hub-vscode-42.out" in cmd


def test_a_job_that_can_never_start_says_so():
    why = "Job's QOS not permitted to use this partition (debug allows debug not low)"
    got = vscode_job.status("42", out(f"PENDING||{why}|N/A"))
    assert got["phase"] == "queued" and got["stuck"]
    assert got["problem"].startswith("This job can't start with this queue and priority. Slurm says: Job's QOS")
    for code in ("InvalidAccount", "QOSMaxWallDurationPerJobLimit", "PartitionTimeLimit", "QOSNotAllowed"):
        assert vscode_job.status("42", out(f"PENDING||{code}|N/A"))["stuck"], code
    for code in ("Priority", "Resources", "QOSMaxCpuPerUserLimit", "AssocGrpCPULimit"):  # these clear by themselves
        assert not vscode_job.status("42", out(f"PENDING||{code}|N/A"))["stuck"], code


def test_a_broken_connection_is_not_a_job_that_ended():
    import pytest
    with pytest.raises(RuntimeError, match="Could not read"):
        vscode_job.status("42", "")  # ssh gave nothing back: no end marker
    with pytest.raises(RuntimeError, match="Could not read"):
        vscode_job.status("42", "@@state \n@@done \n@@log\n")  # cut off before the end
    with pytest.raises(RuntimeError, match="Could not read"):  # squeue said nothing, yet the job still runs
        vscode_job.status("42", out(done="RUNNING|0:0"))
    assert vscode_job.status("42", out(done="COMPLETED|0:0"))["phase"] == "ended"
    assert vscode_job.status("42", out())["phase"] == "ended"  # gone from both: long over


def test_the_command_ends_with_its_marker():
    assert vscode_job.status_command("42").rstrip().endswith("echo @@end")


def test_queued_start_time_attaches_cluster_timezone():
    raw = "@@state PENDING||Resources|2026-12-16T18:10:00\n@@done \n@@tz -0800\n@@log\n\n@@end\n"
    got = vscode_job.status("42", raw)
    assert got["phase"] == "queued" and got["start"] == "2026-12-16T18:10:00-08:00"


# -- the VS Code command line, installed when the cluster has none (2026-12-01 report from a Mac) -------------------

import shutil  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

import pytest  # noqa: E402

from hpc_hub.compute import vscode_job as vj  # noqa: E402


def test_the_job_installs_the_command_line_after_the_setup_and_before_the_tunnel():
    body = vj.job_body("cd ~/thesis", "module load VSCode", "$HOME/vscode_cli/code tunnel")
    lines = body.splitlines()
    assert lines[0] == "cd ~/thesis" and lines[1] == "module load VSCode"  # a module may bring its own code
    assert lines[-1] == "$HOME/vscode_cli/code tunnel"
    assert "command -v code" in body and 'export PATH="$HOME/vscode_cli:$PATH"' in body
    assert "os=cli-alpine-$arch" in body and "arm64" in body


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"), reason="the job runs in bash on the cluster")
def test_the_install_step_is_skipped_when_code_is_there_and_reports_a_failed_download(tmp_path):
    home, bin_dir = tmp_path / "home", tmp_path / "bin"
    (home / "vscode_cli").mkdir(parents=True)
    bin_dir.mkdir()
    fake = home / "vscode_cli" / "code"
    fake.write_text("#!/bin/sh\necho fake-code\n")
    fake.chmod(0o755)
    bash = shutil.which("bash")  # by its full path: the second run's PATH has only the step's own tools
    script = vj.CLI_INSTALL + "\ncode"
    env = {"HOME": str(home), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    out = subprocess.run([bash, "-c", script], capture_output=True, text=True, env=env, timeout=30).stdout
    assert out.strip() == "fake-code"  # already there: nothing downloaded, and it is on PATH
    fake.unlink()
    for tool in ("curl", "wget"):  # no internet on the node: both fail
        (bin_dir / tool).write_text("#!/bin/sh\nexit 7\n")
        (bin_dir / tool).chmod(0o755)
    for tool in ("uname", "mkdir", "tar"):  # only what the step needs: no code from the test machine
        (bin_dir / tool).symlink_to(shutil.which(tool))
    env["PATH"] = str(bin_dir)
    out = subprocess.run([bash, "-c", vj.CLI_INSTALL], capture_output=True, text=True, env=env, timeout=30).stdout
    assert "Installing the VS Code command line" in out and "may have no internet" in out
