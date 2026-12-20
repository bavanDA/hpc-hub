#!/usr/bin/env bash
# A pull request says what it changes the way the update notes do (owner, 2026-12-15: "maybe the info should be
# like exactly what I said, new:, fix:"): the title starts with New: or Fix:, and the description has at least one
# filled-in New: or Fix: line. TITLE and BODY come from the pull request (pr-notes.yml), as data, never as code.
set -u
line='^(New|Fix): *[^ ].{2,}'
ok=1
if ! printf '%s\n' "${TITLE:-}" | grep -qE "$line"; then
  echo "::error::The title should start with New: or Fix:, then a few words, e.g. \"Fix: Globus sign-in opened for the wrong cluster\""
  ok=0
fi
if ! printf '%s\n' "${BODY:-}" | tr -d '\r' | grep -qE "$line"; then
  echo "::error::The description needs at least one filled-in New: or Fix: line (one per change a user would notice)"
  ok=0
fi
[ "$ok" = 1 ] && echo "PR notes OK"
[ "$ok" = 1 ]
