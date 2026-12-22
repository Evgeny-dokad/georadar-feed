"""Local diagnostic status, never invent a successful quote release."""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

reason = sys.argv[1]
if reason not in ("collect-failed", "publish-failed"):
    raise SystemExit(2)
folder = Path("feed")
folder.mkdir(exist_ok=True)
now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
run = os.environ.get("GITHUB_RUN_ID", "")
repo = os.environ.get("GITHUB_REPOSITORY", "")
prior = {}
try:
    prior = json.loads((folder / "status.json").read_text(encoding="utf-8"))
except (FileNotFoundError, ValueError, OSError):
    pass
collected = reason == "publish-failed" and isinstance(prior, dict) and prior.get("collect_ok") is True
payload = {"v": 1, "status": reason, "collect_ok": collected,
           "publish_ok": False if reason == "publish-failed" else None,
           "generated_at": now, "n_quotes": 0, "errors": [reason],
           "run_url": "https://github.com/" + repo + "/actions/runs/" + run if repo and run else None}
(folder / "status.json").write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
