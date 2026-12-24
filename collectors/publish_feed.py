"""Publish complete, validated feed transactions by compare-and-swap.

Re-read the entire existing feed before every push. A clone failure NEVER
becomes branch creation/force push. Only these explicit feed files may be
replaced, and independent files are copied from the latest leased tree.
No secrets or remote command error text are printed.
"""
import json
from copy import deepcopy
import hashlib
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timezone

if __package__:
    from . import publish_diagnostics as diagnostic
    from .market_calendar import NY, session as market_session
else:
    import publish_diagnostics as diagnostic
    from market_calendar import NY, session as market_session

FILES = {"latest.json", "status.json", "market_hist.json", "map.json"}


class Rejected(ValueError):
    def __init__(self, message, counts=None):
        super().__init__(message)
        self.counts = counts


def timestamp(s):
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo:
            return d.astimezone(timezone.utc)
    except (ValueError, TypeError, AttributeError):
        pass
    raise Rejected("invalid publication timestamp")


def read(path):
    if path.is_symlink() or not path.is_file():
        raise Rejected("invalid feed file")
    with path.open(encoding="utf-8") as f:
        obj = json.load(f, parse_constant=lambda _: (_ for _ in ()).throw(Rejected("nonfinite JSON")))
    if not isinstance(obj, dict):
        raise Rejected("feed must be an object")
    return obj


def validate_quotes(v):
    generated = timestamp(v.get("generated_at"))
    if v.get("started_at") is not None:
        started = timestamp(v["started_at"])
        try:
            expected, _ = market_session(started)
        except ValueError as e:
            raise Rejected("market calendar coverage not verified") from e
        if started > generated or v.get("session") != expected:
            raise Rejected("quote release session conflicts with collection start")
    if v.get("v") != 2 or not isinstance(v.get("quotes"), dict):
        raise Rejected("invalid quote release")
    count = len(v["quotes"])
    if count < 3000 or v.get("n_quotes") != count:
        raise Rejected("incomplete quote release")
    release = v.get("release")
    digest = hashlib.sha256(json.dumps(v["quotes"], sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    if not isinstance(release, dict) or not isinstance(release.get("id"), str) or release.get("digest") != digest:
        raise Rejected("invalid quote release digest")
    for q in v["quotes"].values():
        val = q.get("price") if isinstance(q, dict) else None
        if type(val) not in (float, int) or not math.isfinite(val) or val <= 0:
            raise Rejected("invalid quote value")


def source_day(q):
    """A receipt timestamp cannot replace source-day evidence."""
    if not isinstance(q,dict) or q.get("source_at_kind") != "bar_date":
        return None
    d = q.get("source_at")
    if not isinstance(d,str) or q.get("bar_date") != d:
        return None
    try:
        return d if date.fromisoformat(d).isoformat() == d else None
    except ValueError:
        return None


def validate_source_day_progress(new, old):
    # A later receipt does not authorize replacing known dated data by older
    # data or by a fallback without a source day. Fail closed and retain the
    # previous atomic release; the caller records publish-failed status.
    previous, current = old.get("quotes"), new.get("quotes")
    if not isinstance(previous,dict) or not isinstance(current,dict):
        return
    older = unknown = 0
    for sym in previous.keys() & current.keys():
        before, after = source_day(previous[sym]), source_day(current[sym])
        if before is not None:
            if after is None:
                unknown += 1
            elif after < before:
                older += 1
    if older or unknown:
        raise Rejected("quote release would regress an observed source day",
                       {"known_day_regressions": older, "unknown_day_regressions": unknown})


def retention_payload(new, stat, old):
    """Derive per-lease payload from *unmodified* valid collector output.

    Only overlapping observations with a known prior source day may be
    retained. Source, receipt, price and session are never restamped; the
    original kind is preserved in retained_kind, not exposed as current.
    A derived release cannot pretend to satisfy fresh coverage with old rows.
    """
    previous, current = old.get("quotes"), new["quotes"]
    if not isinstance(previous, dict):
        return new, stat
    reasons = {}
    for sym in previous.keys() & current.keys():
        before, after = source_day(previous[sym]), source_day(current[sym])
        if before is not None and (after is None or after < before):
            reasons[sym] = "source_day_unknown" if after is None else "source_day_regression"
    if not reasons:
        return new, stat
    counts = {
        "known_day_regressions": sum(v == "source_day_regression" for v in reasons.values()),
        "unknown_day_regressions": sum(v == "source_day_unknown" for v in reasons.values()),
    }
    # Historical/minimal payloads have no reliable collection session or
    # eligible universe. Keep the original fail-closed guard in that case.
    diag = new.get("diagnostics")
    if not isinstance(diag, dict) or new.get("started_at") is None:
        raise Rejected("quote release would regress an observed source day", counts)
    eligible = diag.get("eligible")
    minimum = diag.get("min_coverage")
    if type(eligible) is not int or eligible <= 0 or type(minimum) is not int or minimum < max(3000, (eligible * 8 + 9) // 10):
        raise Rejected("quote release would regress an observed source day", counts)
    genuine = {sym: q for sym, q in current.items() if sym not in reasons}
    session, ny = market_session(timestamp(new["started_at"]))
    today = ny.date().isoformat()
    current_bars = sum(q.get("kind") == "current" and source_day(q) == today for q in genuine.values())
    # Preserve both collector-universe and previous-release coverage guards.
    if len(genuine) < minimum or len(genuine)*5 < len(previous)*4 or (session == "regular" and current_bars < 3000):
        raise Rejected("quote release would regress an observed source day", counts)
    out, status = deepcopy(new), deepcopy(stat)
    for sym, reason in reasons.items():
        row = deepcopy(previous[sym])
        try:
            received = timestamp(row.get("received_at"))
            day = source_day(row)
            if row.get("retained") is True:
                if row.get("kind") != "retained" or row.get("retained_reason") not in ("source_day_regression", "source_day_unknown"):
                    raise Rejected("quote release would regress an observed source day", counts)
                original_kind = row.get("retained_kind")
            else:
                if any(k in row for k in ("retained", "retained_kind", "retained_reason")):
                    raise Rejected("quote release would regress an observed source day", counts)
                original_kind = row.get("kind")
            if (not day or received >= timestamp(new["generated_at"])
                or day > received.astimezone(NY).date().isoformat()
                or row.get("t") != sym
                or row.get("src") != "Yahoo Finance (batch, delayed)"
                or row.get("url") != f"https://finance.yahoo.com/quote/{sym}"
                or original_kind not in ("current", "close")
                or (original_kind == "current" and day != received.astimezone(NY).date().isoformat())
                or sym in out.get("missing", [])):
                raise Rejected("quote release would regress an observed source day", counts)
        except (Rejected, ValueError, TypeError):
            raise Rejected("quote release would regress an observed source day", counts)
        row.update(kind="retained", retained_kind=original_kind, retained=True, retained_reason=reason)
        out["quotes"][sym] = row
    out["n_quotes"] = len(out["quotes"])
    out["n_current"] = current_bars
    n_yahoo = sum(source_day(q) is not None for q in genuine.values())
    out["diagnostics"].update(yahoo_quotes=n_yahoo, nasdaq_fallback_quotes=len(genuine)-n_yahoo,
        current_bar_count=current_bars, genuine_quote_count=len(genuine), retained_count=len(reasons),
        **counts)
    notice = "retained-source-day: overlapping older or undated observations excluded from current coverage"
    out["errors"] = list(out.get("errors", [])) + [notice]
    out["status"] = "degraded"
    out["release"]["candidate_digest"] = new["release"]["digest"]
    out["release"]["digest"] = hashlib.sha256(json.dumps(out["quotes"], sort_keys=True,
        separators=(",", ":"), ensure_ascii=True).encode()).hexdigest()
    status.update(status="degraded", n_quotes=out["n_quotes"], errors=out["errors"],
                  diagnostics=out["diagnostics"])
    validate_quotes(out)
    return out, status


def write_derived(directory, latest, stat):
    if directory is None:
        raise Rejected("quote release would regress an observed source day")
    directory.mkdir()
    inputs = {}
    for name, obj in (("latest.json", latest), ("status.json", stat)):
        path = directory / name
        path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        inputs[name] = path
    return inputs


def validate_status(v):
    timestamp(v.get("generated_at"))
    if v.get("v") != 1 or type(v.get("collect_ok")) is not bool:
        raise Rejected("invalid status")


def history_dates(obj):
    days = obj.get("dates")
    if not isinstance(days, list) or len(days) > 30 or days != sorted(set(days)):
        raise Rejected("invalid history dates")
    for d in days:
        if date.fromisoformat(d).isoformat() != d:
            raise Rejected("invalid history date")
    for k in ("v", "c"):
        if not isinstance(obj.get(k), dict):
            raise Rejected("invalid history series")
        for series in obj[k].values():
            if not isinstance(series, list) or len(series) > 30:
                raise Rejected("invalid history series")
    return days


def validate_history(new, old):
    """Safe guard/rollback baseline: no historical change is accepted."""
    history_dates(new)
    if old is None:
        raise Rejected("history writes paused pending aligned source dates")
    history_dates(old)
    if new != old:
        raise Rejected("history writes paused pending aligned source dates")


def choose_update(old_dir, inputs, derived_dir=None):
    """Plan updates for one snapshot. Nothing is written until all validate."""
    new = {n: read(p) for n, p in inputs.items()}
    old = {n: read(old_dir / n) for n in FILES if (old_dir / n).exists()}
    selected = dict(inputs)
    latest = new.get("latest.json")
    stat = new.get("status.json")
    history = new.get("market_hist.json")
    if stat is not None:
        validate_status(stat)
        previous = old.get("status.json")
        if previous and timestamp(stat["generated_at"]) < timestamp(previous["generated_at"]):
            # A stale attempt must not overwrite a newer release/status.
            selected = {n: p for n, p in selected.items() if n == "map.json"}
            latest = stat = history = None
    if latest is not None:
        validate_quotes(latest)
        if any("retained" in q or "retained_kind" in q or "retained_reason" in q or q.get("kind") == "retained" for q in latest["quotes"].values()) or "candidate_digest" in latest["release"]:
            raise Rejected("invalid quote release")
        if stat is None or not stat["collect_ok"] or stat.get("publish_ok") is False or stat["generated_at"] != latest["generated_at"] or stat.get("n_quotes") != latest.get("n_quotes") or stat.get("status") != latest.get("status"):
            raise Rejected("quote/status generation mismatch")
        previous = old.get("latest.json")
        if previous is not None:
            old_at, new_at = timestamp(previous.get("generated_at")), timestamp(latest["generated_at"])
            if new_at >= old_at:
                original = latest
                latest, stat = retention_payload(latest, stat, previous)
                if latest is not original:
                    selected.update(write_derived(derived_dir, latest, stat))
                validate_source_day_progress(latest, previous)
            if new_at > old_at and isinstance(previous.get("quotes"), dict) and len(latest["quotes"]) * 5 < len(previous["quotes"]) * 4:
                raise Rejected("quote release loses substantial previous coverage")
            if new_at < old_at:
                selected = {n: p for n, p in selected.items() if n == "map.json"}
                latest = stat = history = None
            elif new_at == old_at and latest != previous:
                raise Rejected("conflicting quote payload at same time")
    elif stat is not None and stat["collect_ok"] and stat.get("publish_ok") is not False:
        existing = old.get("latest.json")
        if not existing or existing.get("generated_at") != stat["generated_at"]:
            raise Rejected("success status without matching quote payload")
    if history is not None:
        if latest is None:
            raise Rejected("history cannot publish without complete quote release")
        validate_history(history, old.get("market_hist.json"))
    if "map.json" in selected:
        new_map = new["map.json"]
        t = timestamp(new_map.get("generated_at"))
        prev = old.get("map.json")
        if prev:
            pt = timestamp(prev.get("generated_at"))
            if t < pt:
                selected.pop("map.json")
            elif t == pt and new_map != prev:
                raise Rejected("conflicting map payload at same time")
    if stat is not None and old.get("status.json"):
        prev = old["status.json"]
        if timestamp(stat["generated_at"]) == timestamp(prev["generated_at"]) and stat != prev:
            raise Rejected("conflicting status payload at same time")
    return {n: p for n, p in selected.items() if not (old_dir / n).is_file()
            or p.read_bytes() != (old_dir / n).read_bytes()}


def git(args, cwd=None):
    p = subprocess.run(["git", *args], cwd=cwd, text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=150)
    if p.returncode:
        raise OSError("git operation failed")
    return p.stdout.strip()


def remote():
    override = os.environ.get("DATA16_TEST_REMOTE")
    if override:
        p = Path(override).resolve()
        if os.environ.get("GITHUB_ACTIONS") == "true" or not p.is_dir():
            raise Rejected("test-only remote rejected")
        return str(p)
    return ("https://x-access-token:" + os.environ["GH_TOKEN"] +
            "@github.com/" + os.environ["GITHUB_REPOSITORY"] + ".git")


def export_snapshot(tree, destination):
    # Destination is a caller-created, fresh temporary directory. Copy only
    # files proven to be in the successfully leased tree, never local inputs.
    dest = Path(destination)
    if not dest.is_dir() or dest.is_symlink() or any(dest.iterdir()):
        raise Rejected("snapshot directory must be empty")
    for n in ("latest.json", "status.json"):
        if (tree / n).is_file() and not (tree / n).is_symlink():
            shutil.copyfile(tree / n, dest / n)


def publish(inputs, url, wait=time.sleep, attempts=4, snapshot_dir=None):
    for attempt in range(1, attempts + 1):
        try:
            with tempfile.TemporaryDirectory(prefix="georadar-publish-") as tmp:
                d = Path(tmp)
                old, out = d / "old", d / "out"
                git(["clone", "-q", "--depth", "1", "-b", "feed", url, str(old)])
                lease = git(["rev-parse", "HEAD"], old)
                selected = choose_update(old, inputs, d / "derived")
                if not selected:
                    if snapshot_dir:
                        export_snapshot(old, snapshot_dir)
                    print("nothing to publish")
                    return 0
                # Preserve the full prior tree (including untouched neighboring JSON).
                shutil.copytree(old, out, ignore=shutil.ignore_patterns(".git"), symlinks=True)
                for n, p in selected.items():
                    dest = out / n
                    if dest.is_symlink():
                        raise Rejected("unsafe existing file")
                    shutil.copyfile(p, dest)
                git(["init", "-q", "-b", "feed"], out)
                git(["config", "user.name", "georadar-feed"], out)
                git(["config", "user.email", "georadar-feed@users.noreply.github.com"], out)
                git(["add", "-A"], out)
                git(["commit", "-q", "-m", "feed " + datetime.now(timezone.utc).isoformat()], out)
                git(["push", "-q", "--force-with-lease=refs/heads/feed:" + lease, url, "feed:feed"], out)
                if snapshot_dir:
                    export_snapshot(out, snapshot_dir)
                print(f"published (attempt {attempt})")
                return 0
        except (Rejected, ValueError, TypeError, KeyError) as exc:
            category = diagnostic.REASONS.get(str(exc), "other_validation") if isinstance(exc, Rejected) else "invalid_input"
            data = diagnostic.normalized(category, getattr(exc, "counts", None))
            print("feed transaction rejected; no publication; " + json.dumps(data, sort_keys=True), file=sys.stderr)
            diagnostic.write_failure(snapshot_dir, data)
            return 2
        except (OSError, subprocess.TimeoutExpired):
            print(f"read/publish attempt {attempt} failed; retrying with fresh lease", file=sys.stderr)
            if attempt < attempts:
                wait(attempt * 5)
    data = diagnostic.normalized("git_or_io_retries_exhausted")
    print("publish failed after retries; no unsafe fallback; " + json.dumps(data, sort_keys=True), file=sys.stderr)
    diagnostic.write_failure(snapshot_dir, data)
    return 1


def main():
    inputs = {}
    for arg in sys.argv[1:]:
        p = Path(arg)
        if p.name not in FILES or p.name in inputs:
            raise SystemExit("unexpected or duplicate feed path")
        # Optional files (e.g. latest on failed collect) may be absent.
        if p.exists() or p.is_symlink():
            if p.is_symlink() or not p.is_file():
                raise SystemExit("unsafe feed path")
            inputs[p.name] = p.resolve()
    if not inputs:
        raise SystemExit("no feed files")
    return publish(inputs, remote(), snapshot_dir=os.environ.get("PUBLISHED_SNAPSHOT_DIR"))


if __name__ == "__main__":
    raise SystemExit(main())
