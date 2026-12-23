"""Where a kept shell stands still in this computer's bash, without HPC Hub's SSH: each script on its stdin, traced."""
import os
import subprocess
import sys
import tempfile
import threading
import time

from hpc_hub.core.fastshell import START, wrap
from tests.fake_sshd import BASH

WIN = sys.platform == "win32"
ENV = {**os.environ, "PATH": os.path.dirname(BASH) + os.pathsep + os.environ["PATH"]}
GUARD = "case ${OSTYPE-} in linux*) ;; *) return 0;; esac; "
assert GUARD in START
MENDED, START = START, START.replace(GUARD, "")
NO_READ = MENDED.replace(GUARD, "return 0; ")
OLD_WRAP = (lambda c, t: wrap(c, t).replace("hh_began $c; echo $c $hh_b >", "echo $c >").replace(
    f' : >"$T/{t}.p"; ', " "))
TWO = lambda w: w("echo out; echo err >&2; exit 3", "HPCHUB_a") + "sleep 1\n" + w("echo two", "HPCHUB_b")  # noqa: E731
READ = '{ read -r x <"/proc/$c/stat"; } 2>/dev/null; echo "rc $? [$x]"\n'


def case(name: str, start: str, text: str, trace: bool = True, limit: float = 20) -> None:
    fd, script = tempfile.mkstemp(suffix=".sh")
    with os.fdopen(fd, "w", newline="\n") as f:
        f.write("exec bash --norc --noprofile -s READY\n")
    p = subprocess.Popen([BASH, script.replace("\\", "/")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=ENV)
    got, began = [], time.monotonic()

    def read(src, mark):
        for line in src:
            got.append(f"{time.monotonic() - began:6.2f} {mark} {line.decode(errors='replace').rstrip()[:400]}")
    readers = [threading.Thread(target=read, args=a, daemon=True) for a in ((p.stdout, "out"), (p.stderr, "err"))]
    for r in readers:
        r.start()
    p.stdin.write((("PS4='+$BASHPID '; set -x\n" if trace else "") + start + text + "\necho ALL-DONE\n").encode())
    p.stdin.flush()  # and stays open, as a kept shell's
    while time.monotonic() - began < limit and not any(" out ALL-DONE" in x for x in got):
        time.sleep(0.05)
    time.sleep(2)
    done = [x for x in got if " out ALL-DONE" in x]
    results = [x for x in got if " out HPCHUB_" in x]
    print(f"\n######## {name}: {'read to the end' if done else 'STANDS STILL'}, {len(results)} results, "
          f"exit {p.poll()}", flush=True)
    for x in got if trace else [y for y in got if " out " in y or "rror" in y]:
        if "+" not in x or START[:40] not in x:
            print("  ", x)
    if not done and WIN:
        ps = subprocess.run([BASH, "-c", "ps -al; for d in /proc/[0-9]*; do echo \"$d $(timeout 5 cat $d/stat 2>&1)\"; "
                             "done"], capture_output=True, text=True, timeout=120, env=ENV)
        print("   ps:\n" + ps.stdout[-3000:] + ps.stderr[-500:])
    p.kill()
    p.wait()


print(BASH, subprocess.run([BASH, "-c", "echo $BASH_VERSION $OSTYPE; uname -a"], capture_output=True, text=True).stdout)
case("as it is", START, TWO(wrap))
case("as it is, no trace", START, TWO(wrap), False)
case("no read of /proc", NO_READ, TWO(wrap))
case("only on Linux", MENDED, TWO(wrap), False)
case("before the change", START, TWO(OLD_WRAP), False)
case("read, a program that runs", "", "sleep 5 & c=$!; " + READ)
case("read, a program that ended", "", "true & c=$!; sleep 1; " + READ)
case("read, the shell itself", "", "c=$$; " + READ)
case("read in the background", "", "{ sleep 5 & c=$!; " + READ.strip() + "; } &\nwait\n")
case("read in the background, then wait", "", "{ sleep 3 & c=$!; " + READ.strip() + "; wait $c; echo waited $?; } &\nwait\n")
case("cat, a program that runs", "", 'sleep 5 & c=$!; cat "/proc/$c/stat"; echo "rc $?"\n')
case("cat in the background, then wait", "",
     '{ sleep 3 & c=$!; x=$(cat "/proc/$c/stat"); echo "[$x]"; wait $c; echo waited $?; } &\nwait\n')
case("-r alone in the background, then wait", "",
     '{ sleep 3 & c=$!; [ -r "/proc/$c/stat" ]; echo "r $?"; wait $c; echo waited $?; } &\nwait\n')
