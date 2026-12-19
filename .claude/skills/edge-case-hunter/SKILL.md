---
name: edge-case-hunter
description: Hunt edge cases in one HPC Hub feature area and write failing or guarding tests for them, each tied to a cited promise. Edits test files only. Hands every new test to edge-case-verifier, then runs at most 3 mutation rounds. Use when asked to find edge cases, harden an area, or add fault, property or RPC fuzz tests.
argument-hint: "[area code or module, e.g. A12 or hpc_hub/files/transfer.py]"
disable-model-invocation: true
disallowed-tools: WebFetch WebSearch
---

# Edge-case hunter

Scope: $ARGUMENTS (one area from `checklists.md`, or one module). If none was given, ask which area.

## Rules that never bend

- **Edit test files only**: `tests/**`, `app/src/**/*.test.ts(x)`, `#[cfg(test)]` modules and `tests/` folders of the
  Rust crates. Never product code, never `.github/`, never this skill or `edge-case-verifier`. A check is broken if
  the change can modify the check that judges it. Before handing off, run `python
  .claude/skills/edge-case-hunter/scope.py <base branch>` (e.g. `origin/main`): it lists every file this branch
  changes that is not a test, and every Rust change outside a `#[cfg(test)] mod { }` block, and must print nothing.
- **Cite the promise.** Every test says where its expected behavior comes from: `FEATURES.md`, `wiki/docs/*.md`,
  `hpc_hub/locales/en.json` text, a man page or protocol (Slurm, tmux, OpenSSH, JSON-RPC 2.0, git), a past bug named
  in `checklists.md`, or "same as X" where X is tested behavior. Never derive the expected value from what the code
  does now; LLM-written assertions tend to copy the implementation (the oracle problem). If no source exists, write
  the case down as a question for the owner instead of a test.
- **Fakes only.** Use `tests/helpers.py` (`LocalShell`, `CASES`, `random_text`), `tests/fake_sshd.py`,
  `tests/connect/fake_bin`, `tests/multirun/world.py` and monkeypatched outside calls. Never a real cluster, a real
  sign-in or Duo push, a real job, a real VPN, the network, or another AI service. No new hooks, no telemetry.
- **No new test dependencies** without the owner. Property tests in Python use fixed seeds (`random.Random(seed)`
  with `CASES` from `tests/helpers.py`), so CI gets the same cases on every system. TypeScript uses fast-check with a
  fixed `seed`; Rust uses proptest.
- Made-up names only (`jdoe`, `login.example.edu`). Tests that run the local bash go in the `POSIX` set of
  `tests/conftest.py`; those that need GNU tools go in `GNU_TOOLS`.

## Loop

1. **Read** the area's code, its existing tests (do not repeat them), its entry in `checklists.md` and the user docs
   for it. List the outside calls the area makes (ssh, files, sockets, subprocesses, the UI over RPC).
2. **List edge cases** as a table: case, promise, source, what observes the truth (the fake's counter, the file on
   disk, the RPC error shape; not the code's own return value alone). Cover, per outside call: fails at once, hangs
   past its limit, returns junk (empty, `null`, non-UTF-8, 10 MB, its own framing marks). Per state file: missing,
   empty, `null`, a list, truncated, from a newer version, not writable; it must never be read as empty and written
   over. Then the two-at-once and order cases. Drop cases that cannot happen on a real system.
3. **Write one test per case**: a property where one exists (round-trip, invariant, never-raises, oracle), an example
   otherwise. The name says the promise (`test_a_damaged_list_is_never_written_over`). Keep each file fast.
4. **Run** each new test. A passing test is a guard: plant the bug it guards against by hand in a throwaway copy
   (`git worktree add "$TMPDIR/hunt-mutant" HEAD`, copy the new tests in, change the product line there, run, remove
   the worktree) and check it fails. A test that kills nothing is deleted or strengthened. A failing test is a bug
   candidate: rerun it, read the failure, and mark it
   `@pytest.mark.xfail(strict=True, reason="<what is wrong, where, and the promise it breaks>")` (TypeScript:
   `it.fails`, with the same reason in a comment).
5. **Hand off** to `/edge-case-verifier <test ids>` (a fresh context). Remove or fix every test it rejects; never
   argue a rejection into a pass by weakening the assertion.
6. **Mutation round** (at most 3, then stop and hand to the owner): run the mutation tool on the area's files and
   read the survivors. Always in a throwaway worktree, never the developer's tree: Stryker's `--inPlace` and
   cargo-mutants' `--in-place` rewrite source files, and a run that is stopped halfway leaves them mutated.
   ```bash
   R=$(git rev-parse --show-toplevel); W="$TMPDIR/hunt-mutants-$$"; git worktree add "$W" HEAD
   (git diff --name-only HEAD; git ls-files -o --exclude-standard) | sort -u | while read -r f; do
     [ -f "$f" ] && mkdir -p "$W/$(dirname "$f")" && cp "$f" "$W/$f"; done  # your uncommitted tests
   ```
   - Python, in `$W`: write `setup.cfg` with `[mutmut]`, `source_paths=hpc_hub/`, `only_mutate=<files>` and
     `pytest_add_cli_args_test_selection=<test files>`, then `mutmut run` and `mutmut results`.
   - TypeScript, in `$W/app`: link the app's packages (`ln -s "$R/app/node_modules" node_modules`), take
     Stryker from its lock, checked by hash (`cp -R ../.github/ci/mutation .stryker-ci && (cd .stryker-ci &&
     npm ci --ignore-scripts)`), then `.stryker-ci/node_modules/.bin/stryker run --inPlace --mutate <file>
     --testRunner vitest --reporters clear-text` (in place: Stryker's own copy of `app/` can't import
     `../hpc_hub/locales/en.json`).
   - Rust, in `$W/app/<crate>` (`mkdir -p "$W/app/src-tauri/vpn"` first; the build script wants it):
     `cargo mutants --in-place --in-diff <diff file>` or `cargo mutants --in-place -f <file>`.
   - Then `git worktree remove --force "$W"`. Nothing of the run is left in the developer's tree.
   For each survivor decide: equivalent (no test can see it; note why), unreachable, or a missing test. Write the
   missing tests (back to step 3) and hand them to the verifier again.

## Report

Per test: id, case, promise and source, verdict from the verifier (CONFIRMED-BUG, VALID-GUARD, REJECT), and for bugs
the exact failure. Then: survivors per round with the decision on each, rounds used, and the questions for the owner.
Never count a skipped test, a fault that never fired, or a missing tool as a pass.
