# Telling the Studio which pull requests merged

When a pull request merges into `main`, the **Studio status** workflow (`.github/workflows/studio-status.yml`, script
`.github/ci/studio_status.py`) tells the owner's Studio which one: the repository, the pull request number, the merge
commit and the merge time. GitHub shows all four publicly anyway.

Which bugs a pull request fixes is kept **only in the Studio**, which is private. The Studio uses this message to
mark those bugs itself. This repository is public, so nothing about bugs goes into it: not in pull requests, commit
messages, workflow logs or this workflow. The workflow does not read pull request titles or descriptions, and it does
not print what the Studio answers.

What it does, from `main`'s own copy after the merge (it never runs a pull request's code):

- asks GitHub which pull request the pushed commit merged (`commits/<sha>/pulls`, keeping only the one whose merge
  commit it is); a direct push to `main` sends nothing;
- sends `POST <STUDIO_URL>/api/v1/fix-merges` with `{"repo", "pr", "sha", "merged_at"}` and the token as a bearer
  token. The Studio records a merge once, so a re-run changes nothing. It may answer 202 (queued: it confirms the
  merge with GitHub itself before it records it); that counts as sent;
- waits out `429` (`Retry-After`) and retries `5xx` and no answer with backoff; never follows a redirect;
- without the token or the URL, ends successfully with a notice (forks, and before the setup below); a wrong setting
  or a refusal fails the run with a fixed message, never the Studio's answer or a traceback: 401 the token is
  unknown, expired or revoked; 403 the token lacks `fixes:write`, or this repository is not in the Studio's
  `FIX_REPOS`; 404 an older Studio; 409 the Studio's owner deleted the record while it was being checked; 422
  GitHub does not show this pull request merged with this commit and time.

**A merge is lost if the Studio can't be reached** for the whole run (five tries over about half a minute of waiting,
or longer when it answers 429): the run fails and nothing retries it later. Once the Studio is back, open the failed
**Studio status** run in the Actions tab and choose **Re-run jobs** (or `gh run rerun <run id> -R bavanDA/hpc-hub`,
with `gh run list -R bavanDA/hpc-hub --workflow studio-status.yml --status failure` to find it). A re-run sends the
same facts, so it is safe to repeat.

## Once, for the owner

The token lives only in a GitHub environment secret, never on a laptop, a cluster or any shared machine.

1. **A token.** In the Studio, signed in as the owner: Account, API tokens for agents, New token. Name it
   `GitHub Actions hpc-hub`, scope **`fixes:write` only**, expiry up to 90 days. It is shown once.
   `fixes:write` allows nothing but reporting a merge; never give CI `bugs:write` or `bugs:read`, which change or
   show bugs.
2. **The environment.** Settings, Environments, New environment `studio`. Deployment branches and tags: **Selected
   branches and tags**, add `main` only. (A job that names an environment that does not exist yet creates it with
   no rules, so create it first.) Or with `gh`:

       gh api -X PUT repos/bavanDA/hpc-hub/environments/studio \
         -F 'deployment_branch_policy[protected_branches]=false' -F 'deployment_branch_policy[custom_branch_policies]=true'
       gh api -X POST repos/bavanDA/hpc-hub/environments/studio/deployment-branch-policies -f name=main -f type=branch

3. **The secret.** `gh secret set STUDIO_TOKEN --env studio -R bavanDA/hpc-hub`, then paste the token at the prompt
   (not on the command line, so it stays out of shell history). Never as a repository secret: those are readable from
   a workflow on any branch.
4. **The URL**, also a secret of `studio` (a variable's value is printed in each run's public log; a secret's is
   masked): `gh secret set STUDIO_URL --env studio -R bavanDA/hpc-hub`, then paste `https://<the Studio's host>` at
   the prompt. Delete any `STUDIO_URL` variable (`gh variable delete STUDIO_URL --env studio -R bavanDA/hpc-hub`).
   `https://host[:port][/path]` only, in ASCII (an international host name in its `xn--` form): `http://`, a user,
   a query, a fragment, a bad port, spaces, invisible or non-ASCII characters fail the run before the token is sent,
   with a fixed message that never repeats the URL or any part of it. GitHub's hosted runners must reach it, so
   it needs a public HTTPS address with a valid certificate; a Studio only on a laptop, a VPN or a cluster can't be
   reached, and the run fails with "no answer from the Studio".
5. **Renew** the token before it expires: make a new one, `gh secret set` it again, revoke the old one. An expired or
   revoked token fails the run with HTTP 401.

The Studio's audit log shows every request the token made, and the Account page shows when it was last used and from
which address.
