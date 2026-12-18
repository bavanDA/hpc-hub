"""A CycloneDX SBOM (JSON) of the frozen backend's Python libraries, read from its lock (packaging/locks/, made by
packaging/lock_deps.py). The Build workflow puts one per system in the release. Standard library only.

    python packaging/sbom.py <lock file> <out file> <version>

Each library has its exact version, its purl and the sha256 of every file of that version the lock allows (the one
installed is among them). The libraries only PyInstaller pulls in (setuptools, altgraph...) freeze the backend but
don't run in it: their scope is "excluded". PyInstaller itself stays "required", as its bootloader ships."""

import json
import re
import sys
import time
import uuid
from pathlib import Path

ROOT_REF = "hpc-hub-backend"
BUILDER = "pyinstaller"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)")
HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse(text: str) -> dict[str, dict]:
    """The lock's pins: {name: {"version", "hashes", "via"}}, via being the names that need it ("" for the input)."""
    pins: dict[str, dict] = {}
    cur = None
    for line in text.splitlines():
        m = PIN.match(line)
        if m:
            cur = pins.setdefault(norm(m.group(1)), {"version": m.group(2), "hashes": [], "via": []})
            continue
        if cur is None:
            continue
        cur["hashes"] += HASH.findall(line)
        via = line.strip()
        if via.startswith("# via"):
            via = via[len("# via"):].strip()
        elif via.startswith("#") and via[1:].strip() and line.startswith("    #   "):
            via = via[1:].strip()
        else:
            continue
        if via:
            cur["via"].append("" if via.startswith("-r ") else norm(via))
    return pins


def purl(name: str, version: str) -> str:
    return f"pkg:pypi/{name}@{version}"


def sbom(lock_text: str, version: str, system: str, timestamp: str, serial: str) -> dict:
    pins = parse(lock_text)
    refs = {n: purl(n, p["version"]) for n, p in pins.items()}
    needs: dict[str, list[str]] = {n: [] for n in pins}
    direct = []
    for name, p in pins.items():
        for parent in p["via"]:
            if parent == "":
                direct.append(name)
            elif parent in needs:
                needs[parent].append(name)
    # what the backend runs: everything reached from the input without going through PyInstaller, and PyInstaller
    runtime, todo = {BUILDER} & set(pins), [n for n in direct if n != BUILDER]
    while todo:
        n = todo.pop()
        if n not in runtime:
            runtime.add(n)
            todo += needs[n]
    components = [{
        "type": "library", "bom-ref": refs[n], "name": n, "version": p["version"], "purl": refs[n],
        "scope": "required" if n in runtime else "excluded",
        "hashes": [{"alg": "SHA-256", "content": h} for h in p["hashes"]],
    } for n, p in sorted(pins.items())]
    dependencies = [{"ref": ROOT_REF, "dependsOn": sorted(refs[n] for n in direct)}]
    dependencies += [{"ref": refs[n], "dependsOn": sorted(refs[c] for c in needs[n])} for n in sorted(pins)]
    return {
        "bomFormat": "CycloneDX", "specVersion": "1.6", "serialNumber": serial, "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": {"components": [{"type": "application", "name": "packaging/sbom.py"}]},
            "component": {"type": "application", "bom-ref": ROOT_REF, "name": ROOT_REF, "version": version,
                          "properties": [{"name": "hpc-hub:system", "value": system}]},
        },
        "components": components,
        "dependencies": dependencies,
    }


def main(argv: list[str]) -> None:
    lock, out, version = Path(argv[0]), Path(argv[1]), argv[2]
    system = lock.stem.removeprefix("backend-")
    doc = sbom(lock.read_text(encoding="utf-8"), version, system,
               time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), uuid.uuid4().urn)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
