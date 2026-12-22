#!/usr/bin/env bash
# A single coherent ref update; implementation tests against a local bare remote.
set -euo pipefail
exec python3 "$(dirname "$0")/publish_feed.py" "$@"
