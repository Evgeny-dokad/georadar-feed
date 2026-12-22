#!/usr/bin/env bash
# Publish files to branch "feed", keeping the other feed files (map.json, market_hist.json, ...).
# Single commit, no history growth. Safe against concurrent publishers (quotes loop vs map feed):
#  - the branch is re-read right before each commit and pushed with --force-with-lease,
#    so a push made by someone else in between triggers a retry instead of being overwritten;
#  - unchanged content is not pushed again (idempotent);
#  - latest.json older than the published one is never published (monotonic generated_at).
# Exits non-zero when publishing fails. Usage: publish_feed.sh <file> [file...]
set -euo pipefail
REPO_URL="https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
for attempt in 1 2 3 4; do
  rm -rf /tmp/pub /tmp/old && mkdir /tmp/pub
  if git clone -q --depth 1 -b feed "$REPO_URL" /tmp/old 2>/dev/null; then
    cp /tmp/old/*.json /tmp/pub/
    lease="--force-with-lease=feed:$(git -C /tmp/old rev-parse HEAD)"
  else
    echo "Cannot read existing feed; refusing unsafe publication" >&2
    sleep $((attempt * 5))
    continue
  fi
  changed=0
  for f in "$@"; do
    [ -f "$f" ] || continue
    b=$(basename "$f")
    if [ "$b" = "latest.json" ] && [ -f /tmp/pub/latest.json ]; then
      stale=$(python3 -c 'import json,sys;n=json.load(open(sys.argv[1])).get("generated_at","");o=json.load(open(sys.argv[2])).get("generated_at","");print(1 if n and o and n<o else 0)' "$f" /tmp/pub/latest.json 2>/dev/null || echo 0)
      if [ "$stale" = "1" ]; then echo "skip $b: older than the published one"; continue; fi
    fi
    if [ -f "/tmp/pub/$b" ] && cmp -s "$f" "/tmp/pub/$b"; then continue; fi
    cp "$f" /tmp/pub/; changed=1
  done
  if [ "$changed" = "0" ]; then echo "nothing to publish"; exit 0; fi
  cd /tmp/pub && git init -q -b feed
  git config user.name "georadar-feed"; git config user.email "georadar-feed@users.noreply.github.com"
  git add -A && git commit -q -m "feed $(date -u +%Y-%m-%dT%H:%MZ)"
  if git push -q "$lease" "$REPO_URL" feed 2>/tmp/push.err; then echo "published (attempt $attempt)"; exit 0; fi
  cat /tmp/push.err >&2; cd - >/dev/null; sleep $((attempt * 5))
done
echo "publish failed after retries" >&2; exit 1
