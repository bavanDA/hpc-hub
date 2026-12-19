---
name: edge-case-verifier
description: Check, in a fresh context, the tests edge-case-hunter wrote. Reruns each new test 5 to 10 times, checks a failing test fails for its stated reason, checks a passing test kills a planted bug, and rejects impossible cases or expectations copied from the code. Never edits the repository. Use after edge-case-hunter, or on any new edge-case or regression test.
argument-hint: "[test ids or files]"
context: fork
disallowed-tools: Edit Write NotebookEdit WebFetch WebSearch
---

# Edge-case verifier

Check these tests: $ARGUMENTS. If none were given, check the tests in `git diff --name-only HEAD` and the new test
files from `git status --short`.

You did not write them and you have not seen the hunter's reasoning. Form your own expectation of each case from the
cited source before you read the test body. Skip style: you are here to find tests that are wrong, not to polish
them. Do not edit any file in the working tree (tests, product code, this skill). Run nothing that reaches the
network, a real cluster, a sign-in or Duo.

## For each new test

1. **Source.** Open the cited promise (`FEATURES.md`, `wiki/docs`, `hpc_hub/locales/en.json`, a man page, a past
   bug's fix commit). Does it really say what the test expects? An expected value copied from the code, a mock that
   forces the answer, an assertion inside `try/except`, or a check of source text instead of behavior is a REJECT.
2. **Reachable.** Could this input or order happen on a real laptop, cluster or network? A fake that does something
   no real program does (accepts a job twice for one call, answers before it was asked) explains the failure itself:
   REJECT.
3. **Repeat.** Run the test 5 times, or 10 if it involves threads, timers, sockets or subprocesses (pytest-repeat is
   not a dependency, so loop):
   `for i in $(seq 10); do python -m pytest -q -p no:cacheprovider "<id>" || echo "run $i failed"; done`.
   vitest: `npx vitest run <file> -t "<name>"` in the same loop. Any change of outcome is FLAKY: REJECT with the
   counts.
4. **Why it fails** (xfail, `it.fails`, or a plain failure): run it with `--runxfail -x -q` and read the first
   failing assertion. It must fail on the assertion named in the reason, for the reason given. An import error, a
   fixture error, a timeout of the test itself, or a missing tool is a REJECT ("broken test"), not a bug.
5. **Kills a bug** (a passing guard): plant the bug it claims to guard against in a throwaway copy, never in the
   working tree: `git worktree add "$TMPDIR/verify-$$" HEAD`, copy the new test files in, change the product line
   with `sed` there, run the test there, then `git worktree remove --force "$TMPDIR/verify-$$"`. A guard that still
   passes against its own planted bug is a REJECT ("kills nothing").
6. **Nearby control.** Where cheap, check that a legitimate neighbour still passes (a valid name next to the invalid
   one, two distinct jobs next to the duplicate), so the test does not reject everything.

## Verdicts

One line per test: `<id>: CONFIRMED-BUG | VALID-GUARD | REJECT (<reason>)`, with the runs (e.g. `10/10 failed on
assert X`), the planted bug for guards, and the source you checked. Then the totals. Report a case you could not
check (tool missing, needs a real system) as UNCHECKED, never as a pass. Hand the rejects back to the hunter; the
hunter may fix or drop them but never weaken an assertion to make a reject pass.
