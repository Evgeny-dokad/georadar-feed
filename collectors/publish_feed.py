"""Publish complete, validated feed transactions by compare-and-swap.

Re-read the entire existing feed before every push. A clone failure NEVER
becomes branch creation/force push. Only these explicit feed files may be
replaced, and independent files are copied from the latest leased tree.
No secrets or remote command error text are printed.
"""
import json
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
    from .market_calendar import NY, history_window, session as market_session
else:
    import publish_diagnostics as diagnostic
    from market_calendar import NY, history_window, session as market_session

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


def verified_history_dates(obj):
    """Only aligned source-bar dates count. Legacy arrays remain read-only."""
    h = obj.get("verified")
    if h is None:
        return []
    if not isinstance(h, dict) or h.get("source_at_kind") != "bar_date" or h.get("legacy_unverified") is not True:
        raise Rejected("invalid verified history provenance")
    days = h.get("dates")
    if not isinstance(days, list) or len(days) > 30 or not all(type(d) is str for d in days) or days != sorted(set(days)):
        raise Rejected("invalid verified history dates")
    for d in days:
        try:
            if date.fromisoformat(d).isoformat() != d:
                raise Rejected("invalid verified history date")
        except ValueError:
            raise Rejected("invalid verified history date")
    v, c = h.get("v"), h.get("c")
    if not isinstance(v, dict) or not isinstance(c, dict) or set(v) != set(c):
        raise Rejected("invalid verified history series")
    for sym in v:
        if not isinstance(v[sym], list) or not isinstance(c[sym], list) or len(v[sym]) != len(days) or len(c[sym]) != len(days):
            raise Rejected("unaligned verified history series")
        for vol, close in zip(v[sym], c[sym]):
            if vol is not None and (type(vol) not in (int,float) or not math.isfinite(vol) or vol < 0):
                raise Rejected("invalid verified historical volume")
            if close is not None and (type(close) not in (int,float) or not math.isfinite(close) or close <= 0):
                raise Rejected("invalid verified historical price")
            if (vol is None) != (close is None):
                raise Rejected("incomplete verified history bar")
    return days


def verified_source_bar(sym, q, day):
    if not isinstance(q, dict):
        return None
    p, vol = q.get("price"), q.get("volume")
    if (q.get("t") != sym or q.get("source_at_kind") != "bar_date" or q.get("source_at") != day or
            q.get("bar_date") != day or q.get("kind") != "current" or
            q.get("src") != "Yahoo Finance (batch, delayed)" or q.get("url") != f"https://finance.yahoo.com/quote/{sym}" or
            type(p) not in (int,float) or not math.isfinite(p) or p <= 0 or
            type(vol) not in (int,float) or not math.isfinite(vol) or vol < 0):
        return None
    return vol, p


def append_verified_day(obj, day, quotes, min_rows=1):
    days = verified_history_dates(obj)
    if days and day <= days[-1]:
        return False
    old = obj.get("verified") or {"source_at_kind":"bar_date","legacy_unverified":True,"dates":[],"v":{},"c":{}}
    dated = {sym:bar for sym,q in quotes.items() if (bar:=verified_source_bar(sym,q,day)) is not None}
    if len(dated) < min_rows:
        return False
    nd = (days + [day])[-30:]
    v, c = {}, {}
    for sym in sorted(set(old["v"]) | set(dated)):
        vol, close = dated.get(sym, (None,None))
        v[sym] = (old["v"].get(sym,[None]*len(days)) + [vol])[-len(nd):]
        c[sym] = (old["c"].get(sym,[None]*len(days)) + [close])[-len(nd):]
    candidate = {**obj,"verified":{"source_at_kind":"bar_date","legacy_unverified":True,"dates":nd,"v":v,"c":c}}
    verified_history_dates(candidate)
    obj["verified"] = candidate["verified"]
    return True


def validate_history(new, old):
    history_dates(new)
    if old is None:
        raise Rejected("history writes paused pending aligned source dates")
    history_dates(old)
    nd = verified_history_dates(new)
    od = verified_history_dates(old) if old is not None else []
    if old is not None and {k:v for k,v in old.items() if k != "verified"} != {k:v for k,v in new.items() if k != "verified"}:
        raise Rejected("legacy history cannot be modified")
    if "verified" not in new:
        # No writer may fabricate a legacy date or downgrade an aligned series.
        if old is None or new != old:
            raise Rejected("verified history downgrade or legacy update")
        return
    if not nd or (od and nd[-1] < od[-1]) or nd != sorted(set(od + nd))[-30:]:
        raise Rejected("verified history regresses")
    if old is not None and od:
        prev, nxt = old["verified"], new["verified"]
        if not set(prev["v"]) <= set(nxt["v"]):
            raise Rejected("verified history would lose existing series")
        for d in set(od) & set(nd):
            p, n = od.index(d), nd.index(d)
            for key in ("v","c"):
                if any(nxt[key][sym][n] != series[p] for sym,series in prev[key].items()):
                    raise Rejected("verified history would revise an existing date")
                if any(series[n] is not None for sym,series in nxt[key].items() if sym not in prev[key]):
                    raise Rejected("verified history would backfill without evidence")
        if nd == od and new != old:
            raise Rejected("conflicting verified history at same date")


def validate_verified_release(new, old, latest, min_rows=3000):
    if "verified" not in new:
        return
    nd = verified_history_dates(new)
    od = verified_history_dates(old) if old is not None else []
    added = sorted(set(nd) - set(od))
    if not added:
        return
    if added != nd[-1:]:
        raise Rejected("verified history can only append one latest date")
    new_day = added[0]
    ny = timestamp(latest.get("generated_at")).astimezone(NY)
    try:
        eligible = history_window(ny)
    except ValueError as e:
        raise Rejected("market calendar coverage not verified") from e
    if new_day != ny.date().isoformat() or not eligible or latest.get("session") not in ("post","closed"):
        raise Rejected("history date is not the completed source-day snapshot")
    h = new["verified"]
    good = 0
    for sym, q in latest.get("quotes",{}).items():
        bar = verified_source_bar(sym,q,new_day)
        if bar is None:
            continue
        vol,p = bar
        if sym not in h["v"] or h["v"][sym][-1] != vol or h["c"][sym][-1] != p:
            raise Rejected("observed source-date bar missing or changed")
        good += 1
    count = sum(series[-1] is not None for series in h["c"].values())
    if good < min_rows or count != good:
        raise Rejected("verified history does not match observed source-day bars")


def choose_update(old_dir, inputs):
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
        if stat is None or not stat["collect_ok"] or stat.get("publish_ok") is False or stat["generated_at"] != latest["generated_at"] or stat.get("n_quotes") != latest.get("n_quotes") or stat.get("status") != latest.get("status"):
            raise Rejected("quote/status generation mismatch")
        previous = old.get("latest.json")
        if previous is not None:
            old_at, new_at = timestamp(previous.get("generated_at")), timestamp(latest["generated_at"])
            if new_at > old_at:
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
        validate_verified_release(history, old.get("market_hist.json"), latest)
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
                selected = choose_update(old, inputs)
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
