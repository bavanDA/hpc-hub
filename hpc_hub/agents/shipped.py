"""The files HPC Hub puts among a person's own in their home folder on a cluster (commands in ~/.local/bin, Claude's
hook, the hpchub skill). One is replaced only while it is exactly a file HPC Hub shipped: a changed one, a link or
another program is the person's and stays, and the Permissions page and the log say so."""

import base64
import shlex

from ..core import applog
from ..core.ssh import SshMaster

PATHS = {"trash": (".local/bin/trash",), "guard": (".claude/hooks/guard.py",), "lock": (".local/bin/remote-lock",),
         "hpchub": (".local/bin/hpchub",), "size": (".local/bin/hpchub-size",),
         "skill": tuple(f"{d}/hpchub/SKILL.md" for d in (".claude/skills", ".codex/skills", ".cursor/skills",
                                                         ".gemini/config/skills"))}
# sha256 of every version there was, the one of now first. Changed a file? Put its new sum first and keep the others
# (tests/agents/test_shipped.py), or the copies on the clusters never update
SUMS = {
    "trash": (
        "bc61516d2da751b0c33f8d052ee326148a05455648670154e562e70aa3507a5c",
        "61c28367ae3534b4c134693a83af234006c61bd9d1e4afac604da27ce711968c",
        "317ca9d4f4abfc99794d71a6f9381ccc25e0f0f9823db6fbabfd2f7a07f95ebb",
        "12e6ef1895672af1c1b49a36d9fdf099193c2bbcfc58b1c56d09b2133fa01d6e",
        "ff0a37a2cc43e110338db426f662c96b5c2480f63f303dc20228e8b0fb1f3122",
        "7af78678b16a942e34cf3eac8351251940d423e811cc215fe0f368f133744ea0",
        "295f771fdda0dbdcea40afa3e5768dbb07db5762f842a2f38b6bfdf8a1ffb560",
        "236a313e352adea773f61a30ddfe1db9f98cde3bcfa3f3ca974d43b1ded86b8c",
        "d58dac6136722557ae0a492fc477254b1339f856bcc0cf5612ba75b19b8b42d2",
        "d9b75ca38f00daa5d61c38cdedb4a282366a874fff8893955030b6e7486d4fd1",
        "b8edb4c35001bea203b7be02627fd673408113bb78fd571b4215a14229a4ece5",
        "33c99237c874d4be9e8801351d7c923f00a7dea5a61af538dbae39cec1ba0268",
        "259b0687a974b9a94047effb673aa04ac27cd72e67137577829e91f49f7e0f75",
        "ee3c967f2e8f83d9440d88831b88c9a8cd92249c34780f8b5f9c6e88ff7d048a",
        "51c85de3995dcead21a8137c10a2bccde72cbfead9df23306c30e5aa427d5876",
    ),
    "guard": (
        "b5889b7b66b3675f0816a68d81bfd12382c488cfec69cf3070386335acd7435b",
        "19514fb30316e50d693336c1d8200a0448510b33cdc5cf4df6ceb7996bffcc7a",
        "4e1a2ddefb60b430064704c456a9339d9d542d6db5153ba90657a83ec2627d3d",
    ),
    "lock": (
        "6d8d1a10143f1333da59546b91b8a0cbd107f076a904f4f470f0226ee47c5592",
        "7311d1cdcd84f0295429fed7b29df3b128ee9c86a77ea50c3f85f26e7b7da4cd",
        "7cce1678e33a38c99a8298530cae3333c3773420996eea083b503968a3be55de",
        "ada82721bb2cff69c8224401c400767406fb1c99bd5c3a85902cd3aae5cd3aac",
        "d0087499bd26cd5e3aeadb1701640105eeabf652051b4c5ac395ccf8c56bc25f",
        "879b96e12296822bfb8ee63dd704abba9b844fe16617b3f9910a8a13bcbeb8f7",
        "fbcf1caa9402a4b5ff496d6fd3dce8beb7fad86d1e96bd42e290070bb5bb2170",
        "55706b45feaae840260c826f5ab998280af46a3221ffe19a09b73d174da29f75",
        "05cdd9795130deeb012d014c96eda8172e3df6d4845af00e3dd65eea7fb8cabf",
        # as the app on Windows sent the older ones: read as cp1252, not UTF-8
        "0d6520a7ebdb7502cfcec658f7a0fbd3e2f1d50a01be41565cc598e58585ae5b",
        "c512b6162a6918f0e6652fb6eee9cf84c4fbf386f8f4153de275e49c4c562768",
        "1df45401f61d556b1cc717e2e181087854b70f815fee0d010eeedaa8100ec08e",
        "c45360b596993a13d446071fc603b1fd8ee1b17a06833116b6c3ba18abeed680",
        "3099adaac211abc9a90088b12de74c988dfa6998e1bb8449cf7b7f1ca31ae1ca",
        "4ea5f351db7456acb068f8427ad77e8e51f28c4e7703629d554e58ea2c03f59d",
    ),
    "hpchub": (
        "5a2e54d8fd3e94d4224c80684c7005cf401a61d2b18a2dddf09f5b6e92fc3f49",
        "2c16136608b627734ea2430a83ddf0d2ac92aa4219019ac10302e878689ab118",
        "8aac5fbe05f5ee11d7372dbe8dcdde02e99035bb2738b6d4e7a38aea39ebaff9",
        "cf3c18f2996c5f29f46bf0250517e4ae42bd024a0df8964d08a40454ac298151",
        "8e359a4720984d24b3457250e9a0bc0db7c54eff7c45800fa322c67a3a16954f",
        "9a83af10020bdb65ab402a905b1809323db55614bbaca19c2b22eef775a450f9",
        "d3a4b321a7836368f0cf1b843b1203bd1e4713350194961dcc2fabc22ce38e54",
        "bdf4beeef3c79d05b09c531019131dc6f86665a071510cba0adae9e743d738ac",
    ),
    "size": (
        "07aeeed456f60d45a4187b934a4fa0b1b5f49b25df9955b045c400995442dea6",
        "a883fb4c5e37567d83b4875c0facfaf98b8d2f9dfdbb0ddbcfed14f0aa49c7d0",
    ),
    "skill": (
        "27af4f4edc4b8d83077c98c3c892fea4317da9b3cf9269ea58fbabf146a93f2d",
        "1fa1f41d667730cc29d819cdace864021697d4d444979b8ce505cc5ef60d3c92",
        "2eb5f31f14aaf9007fc2b5c615ae034bb915083a64d86918aee59a8738e0faad",
        "a295e490f435bc805e18d0e9fa0db26502c8c873d7393504efe9c91b18702a1b",
        "fa74137d029800275ee08dae0e1e2295780c80098237fc64e15e03a5f961c4cf",
        "9a8a1d84ea35cd1fd5ab28939b0a8731e7bb7bbb7bf03c04e8ec88487096f535",
        "4a92d9453991bfda2124018350fd52f6fb4ec3261439b77bb8f94aa6e0ed9a3a",
        "be7e5534fd8fef61402470ef6de4d2136f1a3f280c0ef757764e5cba3dfb9ed1",
        "05988c0524e5973ec4997bf247968bff5cbd6cd76f18a301f4ad4dcc336ac802",
        "8573e16e16cf7b27806ceb5558b339c49598709c54f41bb9958abbedc99e1973",
        "0c8955a960cc1419a552a99b076d57c7b308e22841fb31e5cce2be97562cedba",
        "0b321ccd78c6301e80a9be65cbaff229b284d931407c5c8402fd5a4f7b342ed5",
    ),
}
# $1 a file, $2 the sum of now, $3 the older ones: s = none, ours, old or own (also when there is nothing to sum with)
_SUM = "import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())"
STATE = ("hpchub_sum() { if command -v sha256sum >/dev/null 2>&1; then sha256sum; "
         f"else python3 -I -c '{_SUM}'; fi; }}; "
         'hpchub_state() { s=none; [ -e "$1" ] || [ -L "$1" ] || return 0; s=own; '
         'h=$(hpchub_sum < "$1" 2>/dev/null | cut -c1-64); if [ "$h" = "$2" ]; then s=ours; elif [ ! -L "$1" ]; then '
         'case " $3 " in *" $h "*) s=old ;; esac; fi; }; ')
CAN_SUM = '[ -n "$(hpchub_sum </dev/null 2>/dev/null)" ]'  # after STATE: false where nothing can be told
_told: set[tuple[str, str]] = set()  # (cluster and login, file) the log has told of


def _state(name: str, path: str) -> str:
    return f'hpchub_state "$HOME"/{path} {SUMS[name][0]} {shlex.quote(" ".join(SUMS[name][1:]))}'


def put(name: str, text: str = "", mode: str = "", missing: bool = True, path: str = "", var: str = "") -> str:
    """Shell: the file in place of an older one HPC Hub shipped (and where there is none). $s says what is there.
    var: the shell variable that holds the text in base64, for a line that must stay short; else the line holds it."""
    data = f'"${var}"' if var else base64.b64encode(text.encode()).decode()
    f = f'"$HOME"/{path or PATHS[name][0]}'
    chmod = f'chmod {mode} "$n" && ' if mode else ""
    # written under a name of its own: half a file, from two at once, would count as the person's ever after
    look = _state(name, path or PATHS[name][0])
    return (f"{{ {STATE}{look}; case $s in old{'|none' if missing else ''}) "
            f'mkdir -p "$(dirname {f})" && n=$(mktemp {f}.new.XXXXXX) && '
            f'echo {data} | base64 -d > "$n" && {chmod}'
            f'{{ {look}; case $s in old|none) mv "$n" {f} ;; *) rm -f "$n" ;; esac; }} ;; esac; }}')  # yours meanwhile?


def theirs(ssh: SshMaster, first: str = "true") -> list[tuple[str, str]]:
    """(which, path) of each file there that is the person's own; which is unknown where the cluster has nothing to
    tell with. first: shell to run before looking."""
    look = "; ".join(f'{_state(n, p)}; [ $s != own ] || echo "@@OWN {n} {p}"' for n, ps in PATHS.items() for p in ps)
    out = ssh.run(f"{first}; {STATE}{CAN_SUM} || echo @@NOSUM; {look}; true").stdout
    found = [(x.split()[1], x.split()[2]) for x in out.splitlines() if x.startswith("@@OWN ")]
    if "@@NOSUM" in out.splitlines():
        found = [("unknown", path) for _, path in found]
    at = f"{getattr(ssh, 'username', '')}@{getattr(getattr(ssh, 'cfg', None), 'host', '')}"
    _told.intersection_update({x for x in _told if x[0] != at} | {(at, p) for _, p in found})
    for which, path in found:
        if (at, path) not in _told:
            _told.add((at, path))
            applog.note(f"~/{path} on {at} can't be compared with HPC Hub's (no sha256sum or python3 there), so it "
                        "stays as it is" if which == "unknown" else
                        f"~/{path} on {at} is your own or was changed, so HPC Hub leaves it as it is and doesn't "
                        "update it. The Permissions page says what that means and how to get HPC Hub's")
    return found
