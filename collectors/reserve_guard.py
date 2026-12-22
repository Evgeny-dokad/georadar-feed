"""Only a scheduling decision, never a collector or a publisher.

The first check avoids entering the queue when another quote run is pending.
The second check executes *inside* the same feed job concurrency slot. It
cannot overlap a primary collector; if the queue changed, it checks again
and validates the latest successful publication before collecting.
"""
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
PERIOD = 900
MAX_RESERVE_AGE = 1800
MIN_QUOTES = 3000


def stamp(x):
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        return d.astimezone(timezone.utc) if d.tzinfo else None
    except (TypeError, ValueError):
        return None


def window(now):
    local = now.astimezone(NY)
    minutes = local.hour * 60 + local.minute
    return local.weekday() < 5 and 240 <= minutes < 1205


def active_runs(runs, current_id):
    """Uncertain API records are active; only a completed run is terminal."""
    return [r for r in runs if str(r.get("id")) != str(current_id) and r.get("status") != "completed"]


def recent(latest, status, now, minimum=MIN_QUOTES):
    """Fresh *publication* with adequate current daily-bar coverage, not live price."""
    at = stamp(latest.get("generated_at"))
    quotes = latest.get("quotes")
    if at is None or not isinstance(quotes, dict) or not isinstance(status, dict):
        return False
    if not (0 <= (now - at).total_seconds() < PERIOD):
        return False
    if (status.get("collect_ok") is not True or status.get("publish_ok") is False
            or status.get("status") not in ("ok", "degraded")
            or status.get("generated_at") != latest.get("generated_at")):
        return False
    day = now.astimezone(NY).date().isoformat()
    current = sum(isinstance(q, dict) and q.get("source_at_kind") == "bar_date"
                  and q.get("source_at") == day for q in quotes.values())
    return len(quotes) >= minimum and current >= minimum


def primary_delay(latest, status, now, minimum=MIN_QUOTES):
    """Primary scheduled collection continues, but doesn't immediately recollect."""
    if not recent(latest, status, now, minimum):
        return 0
    return max(1, PERIOD - int((now - stamp(latest["generated_at"])).total_seconds()))


def gh_json(path, paginate=False):
    cmd = ["gh", "api", path]
    if paginate:
        cmd += ["--paginate", "--slurp"]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, timeout=90, check=True)
    return json.loads(result.stdout)


def runs():
    repo = os.environ["GITHUB_REPOSITORY"]
    pages = gh_json(f"repos/{repo}/actions/workflows/quotes-feed.yml/runs?per_page=100", True)
    if not isinstance(pages, list) or not pages:
        raise ValueError("no run pages")
    rows = []
    for p in pages:
        if not isinstance(p, dict) or not isinstance(p.get("workflow_runs"), list):
            raise ValueError("invalid run page")
        rows.extend(p["workflow_runs"])
    if not all(isinstance(r, dict) and "id" in r for r in rows):
        raise ValueError("invalid run row")
    return rows


def snapshot():
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]
    with tempfile.TemporaryDirectory() as d:
        url = "https://x-access-token:" + token + "@github.com/" + repo + ".git"
        subprocess.run(["git", "clone", "-q", "--depth", "1", "-b", "feed", url, d],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        def payload(name):
            p = Path(d) / name
            if not p.exists():
                return {}
            with p.open(encoding="utf-8") as f:
                return json.load(f)
        latest, status = payload("latest.json"), payload("status.json")
        if not isinstance(latest, dict) or not isinstance(status, dict):
            raise ValueError("invalid feed snapshot")
        return latest, status


def decide(mode, now):
    if mode in ("preflight", "reserve"):
        if not window(now):
            return "skip: outside collection window", 0
        rows = runs()
        current = next((r for r in rows if str(r["id"]) == os.environ["GITHUB_RUN_ID"]), None)
        if current is None:
            raise ValueError("current run absent")
        created = stamp(current.get("created_at"))
        if created is None or not 0 <= (now - created).total_seconds() <= MAX_RESERVE_AGE:
            return "skip: reserve request expired", 0
        if active_runs(rows, os.environ["GITHUB_RUN_ID"]):
            return "skip: another quote run is pending or active", 0
    latest, status = snapshot()
    if mode == "primary":
        return "proceed", primary_delay(latest, status, now)
    if recent(latest, status, now):
        return "skip: recent valid daily-bar publication", 0
    return "proceed", 0


def main():
    mode = sys.argv[1]
    if mode not in ("preflight", "reserve", "primary"):
        raise SystemExit(2)
    try:
        result, seconds = decide(mode, datetime.now(timezone.utc))
    except Exception:
        # Never let an uncertain read create a redundant reserve collection.
        # Fail closed for both trigger types on failed snapshot reads; the next scheduled
        # opportunity can recover, and Actions reports the actual error.
        print("cannot verify active runs or published snapshot", file=sys.stderr)
        raise SystemExit(2)
    if mode == "primary":
        print(seconds)
    elif result == "proceed":
        print("true")
    else:
        print(result, file=sys.stderr)
        print("false")


if __name__ == "__main__":
    main()
