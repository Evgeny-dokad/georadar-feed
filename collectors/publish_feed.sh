#!/usr/bin/env bash
# Publish files to branch "feed", keeping the other feed files.
# Single force-pushed commit: no history growth. Usage: publish_feed.sh <file> [file...]
set -euo pipefail
REPO_URL="https://x-access-token:${GH_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
rm -rf /tmp/pub && mkdir /tmp/pub
git clone -q --depth 1 -b feed "$REPO_URL" /tmp/old 2>/dev/null && cp /tmp/old/*.json /tmp/pub/ || true
for f in "$@"; do [ -f "$f" ] && cp "$f" /tmp/pub/; done
cd /tmp/pub && git init -q -b feed
git config user.name "georadar-feed"; git config user.email "georadar-feed@users.noreply.github.com"
git add -A && git commit -q -m "feed $(date -u +%Y-%m-%dT%H:%MZ)"
git push -q -f "$REPO_URL" feed
