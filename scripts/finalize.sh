#!/bin/sh
# Stamp the repository URL and code commit into SUBMISSION.md, under your own
# git identity, and print the SHA to submit. Run once, before the deadline.
#   scripts/finalize.sh https://github.com/<you>/yubi-challenge-23BPS1113
set -eu
cd "$(dirname "$0")/.."
url=${1:?usage: scripts/finalize.sh <repository url>}
git config user.name >/dev/null && git config user.email >/dev/null || { echo "set git user.name and user.email first" >&2; exit 1; }
[ -z "$(git status --porcelain)" ] || { echo "commit or discard local changes first" >&2; exit 1; }
grep -q 'REPO_URL' SUBMISSION.md || { echo "already finalized" >&2; exit 1; }
git rebase -q --root --exec 'git commit -q --amend --no-edit --reset-author'
code=$(git rev-parse HEAD)
sed -e "s|REPO_URL|$url|" -e "s|COMMIT_SHA|$code (code freeze)|" SUBMISSION.md > SUBMISSION.tmp
mv SUBMISSION.tmp SUBMISSION.md
git commit -q -am "docs: stamp repository URL and code commit"
echo "Push, then give your coordinator this SHA:"
git rev-parse HEAD
