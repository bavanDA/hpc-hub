"""Build records (GitHub build provenance attestations) for every file a release, a beta or a quick fix publishes,
made before the files go out: gh attestation verify <file> --repo bavanDA/hpc-hub (README, Verify your download).
Read as text, like tests/test_workflow_secrets.py: CI's test runs have no YAML library."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
ATTEST = "uses: actions/attest-build-provenance@"  # pinned by commit (test_workflow_pinning.py)
PERMISSIONS = "    permissions:\n      contents: write\n"
RECORDS = "      id-token: write\n      attestations: write\n"


def job(workflow: str, name: str) -> str:
    """One job's text, up to the next line indented exactly two spaces (the next job)."""
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    start = text.index(f"\n  {name}:\n")
    end = re.search(r"\n  [^ \n]", text[start + 1:])
    return text[start:start + 1 + end.start() if end else len(text)]


def steps(job_text: str) -> list[str]:
    return job_text.split("\n      - ")[1:]


def only(items: list[str], needle: str) -> int:
    found = [i for i, s in enumerate(items) if needle in s]
    assert len(found) == 1, (needle, found)
    return found[0]


def test_a_release_and_a_beta_attest_every_file_before_publishing():
    release = job("build.yml", "release")
    assert "    if: inputs.publish || inputs.beta\n" in release  # a test build publishes and attests nothing
    assert PERMISSIONS in release and RECORDS in release.split("steps:")[0]
    s = steps(release)
    made = only(s, "packaging/release.py built out")
    attest = only(s, ATTEST)
    assert s[attest].rstrip().endswith("with:\n          subject-path: out/*")  # SHA256SUMS.txt, latest.json too
    published = [i for i, st in enumerate(s) if "gh release " in st]
    assert len(published) == 2 and made < attest < min(published)
    assert all("out/*" in s[i] for i in published)  # what is published is what was attested



def test_the_release_carries_its_signed_build_record():
    s = steps(job("build.yml", "release"))
    attest = only(s, ATTEST)
    assert "\n        id: records\n" in s[attest]
    record = only(s, ".intoto.jsonl")
    assert "BUNDLE: ${{ steps.records.outputs.bundle-path }}" in s[record]
    assert s[record].rstrip().endswith('run: cp "$BUNDLE" "out/HPC-Hub_${V}.intoto.jsonl"')
    published = [i for i, st in enumerate(s) if "gh release " in st]
    assert attest < record < min(published)  # in out/, so both publish steps upload it

def test_only_the_jobs_that_publish_can_make_attestations():
    for workflow, name in (("build.yml", "installers"), ("build.yml", "tests"), ("quick-fix.yml", "build")):
        assert "id-token" not in job(workflow, name) and "attestations: write" not in job(workflow, name)


def test_a_quick_fix_attests_its_signed_zip_and_feed_before_publishing():
    sign = job("quick-fix.yml", "sign")
    assert PERMISSIONS in sign and RECORDS in sign.split("steps:")[0]
    s = steps(sign)
    signed = only(s, "--add-signature")
    named = only(s, 'mv out/quick-fix.json "out/$FEED"')
    attest = only(s, ATTEST)
    publish = only(s, "gh release upload")
    assert signed < named < attest < publish
    assert s[attest].rstrip().endswith(
        "subject-path: |\n            out/quick-fix-*.zip\n            out/${{ needs.build.outputs.feed }}")
    uploads = [line.split()[4] for line in s[publish].splitlines() if "gh release upload" in line]
    assert uploads == ["out/quick-fix-*.zip", '"out/$FEED"']
