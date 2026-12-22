"""Agent skills on a cluster. Folders the agents manage themselves (MANAGED) are listed but never removed."""

import re
import shlex
from dataclasses import dataclass
from pathlib import Path

from ..core import applog, hub_dir
from ..core.file_names import quote, unpack
from ..core.ssh import SshMaster
from ..core.text import t
from ..files import remote_fs

TARGETS = {"claude": ("Claude", ".claude/skills"), "codex": ("ChatGPT", ".codex/skills"),
           "cursor": ("Cursor", ".cursor/skills"), "agy": ("Antigravity", ".gemini/config/skills")}
CATALOG = Path(__file__).parent / "skill_catalog"
MANAGED = ("/synced/", "/.system/")
REPOS = ".hpc-hub/skill-repos"
DEFAULT_REPO = "https://github.com/mattpocock/skills.git"

# prints for every SKILL.md under the given folders: its folder, NUL, its name and description on a line each, NUL
SCAN = r"""for base in "$@"; do
  [ -d "$base" ] || continue
  find -L "$base" -maxdepth 6 -name SKILL.md -not -path '*/.git/*' -print0 2>/dev/null |
  while LC_ALL=C IFS= read -r -d '' f; do
    printf '%s\0' "${f%/*}"
    awk '{sub(/\r$/, "")} NR==1 && $0!="---" {bad=1; exit} /^---/ {n++; if (n==2) exit; next}
      /^name:/ {sub(/^name: */, ""); name=$0} /^description:/ {sub(/^description: */, ""); desc=$0}
      END {if (!bad) {gsub(/^"|"$/, "", desc); print name; print desc}}' "$f" |
      tr -d '\000'  # a file's own text never begins another entry
    printf '\0'
  done
done"""


@dataclass
class Skill:
    path: str  # its folder
    name: str
    description: str = ""
    target: str = ""  # claude / codex for installed ones
    managed: bool = False  # synced or built in: leave it alone

    @property
    def folder(self) -> str:
        return self.path.rstrip("/").rsplit("/", 1)[-1]


def parse(text: str, target: str = "") -> list[Skill]:
    out, parts = [], text.split("\0")
    for path, said in sorted(zip(parts[::2], parts[1::2])):
        name, line_end, desc = said.partition("\n")
        if line_end and path.startswith("/"):  # nothing is said of a file that doesn't begin as a skill
            out.append(Skill(path, name or path.rsplit("/", 1)[-1], desc.strip(), target,
                             any(m in path + "/" for m in MANAGED)))
    return out


def _scan(ssh: SshMaster, folders: list[str]) -> str:
    res = ssh.run(f"set -o pipefail; bash -c {shlex.quote(SCAN)} _ {' '.join(folders)} | base64", timeout=60)
    if res.returncode != 0 and not res.stdout.strip():  # the page then lists none: say why
        said = res.stderr.strip()
        getattr(ssh, "log", applog.note)(f"Skills: looking for skills failed (exit code {res.returncode})"
                                         + (f": {said.splitlines()[-1]}" if said else ""))
    return unpack(res.stdout)


def installed(ssh: SshMaster) -> list[Skill]:
    out = []
    for target, (_, rel) in TARGETS.items():
        out += parse(_scan(ssh, [f'"$HOME"/{rel}']), target)
    return out


def repo_folder(url: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", re.sub(r"^https?://|\.git$", "", url.strip())).strip("-")
    return f'"$HOME"/{REPOS}/{shlex.quote(slug or "repo")}'


def browse(ssh: SshMaster, url: str) -> list[Skill]:
    if not re.match(r"^(https://|git@)[\w.@:/~-]+$", url.strip()):
        raise ValueError(t("backend.skills.badAddress"))
    d = repo_folder(url)
    get = (f"{hub_dir.PRIVATE} && if [ -d {d}/.git ]; then git -C {d} pull -q --ff-only; "
           f"else mkdir -p \"$HOME\"/{REPOS} && git clone -q --depth 1 {shlex.quote(url.strip())} {d}; fi")
    res = ssh.run(f"timeout 120 bash -c {shlex.quote(get)}", timeout=150, fast=True)
    if res.returncode != 0:
        raise ValueError(res.stderr.strip() or t("backend.skills.repoFailed"))
    return parse(_scan(ssh, [d]))


def _aside(names: list[str]) -> str:
    """Shell: skill folders already there go to ~/.hpc-hub/old-skills (you may have changed them)."""
    return (f'{hub_dir.PRIVATE} && old="$HOME/.hpc-hub/old-skills/$(date +%F-%H%M%S)-$$" && '
            f"for d in {' '.join(names)}; do [ ! -e \"$d\" ] && [ ! -L \"$d\" ] || {{ "
            'mkdir -p "$old" && mv -- "$d" "$(mktemp -d "$old/XXXX")"; } || exit 1; done')


def own_folder(name: str) -> str:
    """name, when it is a folder in an agent's skills folder, and not that folder itself or the one around it."""
    if name in ("", ".", "..") or "/" in name:
        raise ValueError(t("backend.skills.noSkill", folder=name or "/"))
    return name


def install_command(skills: list[Skill], targets: list[str]) -> str:
    """Copy each skill folder into each agent's skills folder (an older copy goes to ~/.hpc-hub/old-skills)."""
    steps = []
    for target in targets:
        dest = f'"$HOME"/{TARGETS[target][1]}'
        steps.append(f"mkdir -p {dest}")
        for sk in skills:
            name = quote(own_folder(sk.folder))
            steps.append(f"{_aside([f'{dest}/{name}'])} && cp -r {quote(sk.path)} {dest}/{name}")
    return " && ".join(steps)


def front_matter(text: str) -> dict[str, str]:
    """name/description from a SKILL.md header (the part between the first two --- lines)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key.strip() in ("name", "description"):
            out[key.strip()] = value.strip().strip('"')
    return out


def catalog(folder: Path = CATALOG) -> list[Skill]:
    out = []
    for f in sorted(folder.glob("*/SKILL.md")):
        meta = front_matter(f.read_text(encoding="utf-8", errors="replace"))
        out.append(Skill(str(f.parent), meta.get("name") or f.parent.name, meta.get("description", "")))
    return out


def install_local(ssh: SshMaster, picked: list[Skill], targets: list[str]) -> None:
    for target in targets:
        home = ssh.run('echo $HOME').stdout.strip()
        if not home.startswith("/"):  # 2026-12-06: no answer made it /.claude/skills, at the file system's top
            getattr(ssh, "log", applog.note)("Skills: the cluster didn't say where your home folder is")
            raise ValueError(t("backend.skills.couldNotPrepare", folder=f"~/{TARGETS[target][1]}"))
        dest = f"{home}/{TARGETS[target][1]}"
        names = [shlex.quote(f"{dest}/{own_folder(Path(sk.path).name)}") for sk in picked]
        res = ssh.run(f"mkdir -p {shlex.quote(dest)} && {_aside(names)}")
        if res.returncode != 0:
            raise ValueError(res.stderr.strip() or t("backend.skills.couldNotPrepare", folder=dest))
        for sk in picked:
            remote_fs.upload(ssh, sk.path, dest)


def remove_command(skill: Skill) -> str:
    if skill.managed or not skill.target:
        raise ValueError(t("backend.skills.managedByAgent", name=skill.name))
    return f'rm -rf "$HOME"/{TARGETS[skill.target][1]}/{quote(own_folder(skill.folder))}'
