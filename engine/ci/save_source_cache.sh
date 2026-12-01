#!/usr/bin/env bash
# Kharkiv job only (shared_cache.owner): save engine/data/source-cache (the
# shared Suspilne RSS copy, meta.json with fetch times and host backoff) as a
# single force-pushed commit on the `source-cache` branch. The Odesa and Dnipro
# jobs restore that branch before they run. Runs even if the update failed so
# a recorded 403 backoff is never lost. Pushes only when something changed.
set -euo pipefail
DIR="${SOURCE_CACHE_DIR:-engine/data/source-cache}"
BRANCH="${SOURCE_CACHE_BRANCH:-source-cache}"
[[ -f "$DIR/meta.json" ]] || { echo "no shared source cache to save"; exit 0; }

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

entries=""
for f in "$DIR"/*; do
  [[ -f "$f" && "$f" != *.tmp ]] || continue
  entries+="100644 blob $(git hash-object -w "$f")"$'\t'"$(basename "$f")"$'\n'
done
tree=$(printf '%s' "$entries" | git mktree)
old_tree=$(git rev-parse -q --verify "refs/remotes/origin/$BRANCH^{tree}" 2>/dev/null || true)
if [[ "$tree" == "$old_tree" ]]; then
  echo "source cache unchanged"
  exit 0
fi
commit=$(git commit-tree "$tree" -m "source cache $(TZ=Europe/Kyiv date '+%Y-%m-%d %H:%M:%S') Europe/Kiev")
for i in 1 2 3 4; do
  if git push --force origin "$commit:refs/heads/$BRANCH"; then echo "$BRANCH updated"; exit 0; fi
  [[ "$(git ls-remote origin "refs/heads/$BRANCH" | cut -f1)" == "$commit" ]] && { echo "$BRANCH updated"; exit 0; }
  sleep $((i * 5))
done
echo "WARNING: could not push $BRANCH (the next run refetches when due)"
exit 0
