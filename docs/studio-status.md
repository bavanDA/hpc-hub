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
  token. The Studio records a merge once, so a re-run changes nothing;
- waits out `429` (`Retry-After`) and retries `5xx` and no answer with backoff; never follows a redirect;
- without the token or the URL, ends successfully with a notice (forks, and before the setup below); a wrong setting
  or a refusal (401 expired token, 403 missing scope, 404 an older Studio) fails the run.

## Once, for the owner

The token lives only in a GitHub environment secret, never on a laptop, a cluster or any shared machine.

1. **A token.** In the Studio, signed in as the owner: Account, API tokens for agents, New token. Name it
   `GitHub Actions hpc-hub`, scope **`bugs:write` only**, expiry up to 90 days. It is shown once.
2. **The environment.** Settings, Environments, New environment `studio`. Deployment branches and tags: **Selected
   branches and tags**, add `main` only. (A job that names an environment that does not exist yet creates it with
   no rules, so create it first.) Or with `gh`:

       gh api -X PUT repos/bavanDA/hpc-hub/environments/studio \
         -F 'deployment_branch_policy[protected_branches]=false' -F 'deployment_branch_policy[custom_branch_policies]=true'
       gh api -X POST repos/bavanDA/hpc-hub/environments/studio/deployment-branch-policies -f name=main -f type=branch

3. **The secret.** `gh secret set STUDIO_TOKEN --env studio -R bavanDA/hpc-hub`, then paste the token at the prompt
   (not on the command line, so it stays out of shell history). Never as a repository secret: those are readable from
   a workflow on any branch.
4. **The URL.** `gh variable set STUDIO_URL --env studio -R bavanDA/hpc-hub --body https://studio.example.edu`.
   `https://` only: an `http://` URL fails the run before the token is sent. GitHub's hosted runners must reach it,
   so it needs a public HTTPS address with a valid certificate; a Studio only on a laptop, a VPN or a cluster can't
   be reached, and the run fails with "no answer from the Studio".
5. **Renew** the token before it expires: make a new one, `gh secret set` it again, revoke the old one. An expired or
   revoked token fails the run with HTTP 401.

The Studio's audit log shows every request the token made, and the Account page shows when it was last used and from
which address.
