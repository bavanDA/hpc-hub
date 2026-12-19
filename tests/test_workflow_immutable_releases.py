"""Immutable releases (a repository setting): a release published while it is on can't have its files or tag changed,
and its tag can never be used again. So a release is made as a draft with every file and only then published, and
the rolling beta release, made before the setting, is updated in place and never made again by the workflow
(docs/releasing.md, Immutable releases). Read as text: CI's test runs have no YAML library."""

from tests.test_workflow_attestations import job, only, steps


def test_a_release_is_a_draft_with_every_file_before_it_is_published():
    s = steps(job("build.yml", "release"))
    run = s[only(s, "\n          gh release create \"v$V\"")]
    guard = run.index('gh release view "v$V"')
    create = run.index('gh release create "v$V" out/* --draft ')
    count = run.index("find out -maxdepth 1 -type f | wc -l")
    compare = run.index('if [ "$got" != "$want" ]; then')
    publish = run.index('gh release edit "v$V" --draft=false --latest')
    assert guard < create < count < compare < publish
    assert "--latest" not in run[create:run.index("\n", create)]  # a draft isn't the latest yet
    assert "exit 1" in run[compare:publish]  # too few files: it stays a draft
    assert "is released already" in run[guard:create] and "exit 1" in run[guard:create]


def test_the_beta_is_updated_in_place_and_never_made_by_the_workflow():
    s = steps(job("build.yml", "release"))
    run = s[only(s, "name: Publish the beta")]
    assert not [line for line in run.splitlines() if line.strip().startswith("gh release create")]  # only advice
    missing = run.index("if ! gh release view beta")
    assert "::error::The rolling beta release is missing" in run[missing:] and "immutable-releases" in run[missing:]
    assert run.index("exit 1", missing) < run.index("gh release upload beta out/* --clobber")
