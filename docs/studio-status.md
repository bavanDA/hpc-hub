# Marking fixed bugs done in the Studio

When a pull request that fixes bugs from the bug ledger merges into `main`, the **Studio status** workflow
(`.github/workflows/studio-status.yml`, script `.github/ci/studio_status.py`) marks those bugs **done** in the owner's
Studio and adds a note to each: `Fixed in PR #66 (1a2b3c4), merged 2026-12-19`.

## In the pull request: the `Ledger:` line

List the ledger ids the pull request fixes on a line of its description that starts with `Ledger:`:

    Fix: quote branch names in the LaTeX git commands
    Ledger: H01, VA-a1, TM-C05

- Ids are separated by commas or spaces. Each must look like a ledger id (`H01`, `T12`, `VA-a1`, `TM-C05`,
  `PB-x1`); anything else is skipped and only counted. At most 200 per pull request.
- Several `Ledger:` lines add up. `Ledger: none` says there are none. Lines inside `<!-- -->` don't count.
- No `Ledger:` line: the first column of a table whose first header names the bug (`Bug`, `Bug id`, `ID`,
  `Ledger`) is read instead. The `Ledger:` line is clearer; use it.

The workflow runs once the merge is pushed to `main`. For each id it:

- marks the bug `done` and appends the note, in the Studio project `hpc-hub` (variable `STUDIO_PROJECT` to change);
- leaves a bug the owner set to **ignored** as it is;
- skips a bug that already has this pull request's note (a re-run adds nothing);
- warns and goes on when the Studio has no bug with that id.

It finds bugs with one list of the project's bugs (`GET /api/v1/bugs?project=hpc-hub`, up to 500), or past 500 with
one exact lookup per id (`GET /api/v1/bugs?project=hpc-hub&key=<id>`), and keeps only an exact match of project and
id.

The run's summary lists what was updated, not found and skipped. It never runs a pull request's code: it starts from
`main`'s own copy after the merge, and reads the description through the API as data.

## Once, for the owner: the `studio` environment

The Studio token lives only in a GitHub environment secret. Until both the secret and the URL are set, the workflow
ends successfully with a notice and changes nothing (so forks never fail).

1. **A token.** In the Studio, signed in as the owner: Account, API tokens for agents, New token. Name it
   `GitHub Actions hpc-hub`, scopes **`bugs:read` and `bugs:write`** (write does not imply read, and the workflow
   reads a bug to find it and to check it is not ignored), expiry up to 90 days. The token is shown once. `bugs:read`
   also shows open security findings: this token goes nowhere but the secret below.
2. **The environment.** Settings, Environments, New environment `studio`. Deployment branches and tags: **Selected
   branches and tags**, add `main` only. (A job that names an environment that does not exist yet creates it with
   no rules, so create it first.) Or with `gh`:

       gh api -X PUT repos/bavanDA/hpc-hub/environments/studio \
         -F 'deployment_branch_policy[protected_branches]=false' -F 'deployment_branch_policy[custom_branch_policies]=true'
       gh api -X POST repos/bavanDA/hpc-hub/environments/studio/deployment-branch-policies -f name=main -f type=branch

3. **The secret.** `gh secret set STUDIO_TOKEN --env studio -R bavanDA/hpc-hub` and paste the token at the prompt
   (not on the command line, so it stays out of shell history). Never as a repository secret: those are readable from
   a workflow on any branch.
4. **The URL.** `gh variable set STUDIO_URL --env studio -R bavanDA/hpc-hub --body https://studio.example.edu`.
   `https://` only: an `http://` URL fails the run before the token is sent. The Studio must be reachable from
   GitHub's hosted runners, so at a public HTTPS address with a valid certificate; a Studio only on a laptop, a VPN
   or a cluster can't be reached, and the run fails with "no answer from the Studio".
5. **Renew** the token before it expires: make a new one, `gh secret set` it again, revoke the old one. An expired or
   revoked token fails the run with HTTP 401.

Nothing on the cluster or on a laptop holds this token. The Studio's audit log shows every change it made
(`token.write`, `bug.triage`), and the Account page shows when it was last used and from which address.
