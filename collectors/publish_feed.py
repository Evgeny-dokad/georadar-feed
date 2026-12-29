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
    from .market_calendar import NY, regular_close, session as market_session
    from .fx_contract import validate_fx_release, validate_fx_pair, validate_status_fx
    from .auxiliary_integrity import validate_aux_pair, validate_aux_status
    from .observed_scan import validate_pair as validate_scan_pair, status_present as validate_scan_status, finalize as finalize_scan, bind as bind_scan
else:
    import publish_diagnostics as diagnostic
    from market_calendar import NY, regular_close, session as market_session
    from fx_contract import validate_fx_release, validate_fx_pair, validate_status_fx
    from auxiliary_integrity import validate_aux_pair, validate_aux_status
    from observed_scan import validate_pair as validate_scan_pair, status_present as validate_scan_status, finalize as finalize_scan, bind as bind_scan

FILES = {"latest.json", "status.json", "market_hist.json", "map.json"}
# Internal publisher-owned metadata, NOT accepted from caller, NOT exported
# to Drive/legacy latest consumers. Preserve prior last-good rows here only.
QUARANTINE = "quote_quarantine.json"
MAX_QUARANTINE = 20000
ARCHIVE_KEYS = frozenset(("v", "generated_at", "records", "digest"))
LISTINGS = {
    ("NMS", "NasdaqGS"): ("XNAS", "NASDAQ"),
    ("NGM", "NasdaqGM"): ("XNAS", "NASDAQ"),
    ("NCM", "NasdaqCM"): ("XNAS", "NASDAQ"),
    ("NYQ", "NYSE"): ("XNYS", "NYSE"),
    ("ASE", "NYSE American"): ("XASE", "AMEX"),
    ("PCX", "NYSEArca"): ("ARCX", "NYSE ARCA"),
}
RETAINED_FIELDS = frozenset(("retained", "retained_kind", "retained_reason"))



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
    duplicates = False
    def pairs(items):
        nonlocal duplicates
        out = {}
        for key, value in items:
            if key in out:
                duplicates = True
            out[key] = value
        return out
    with path.open(encoding="utf-8") as f:
        obj = json.load(f, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(Rejected("nonfinite JSON")))
    if duplicates and isinstance(obj, dict) and ("aux_digest" in obj or
            isinstance(obj.get("release"), dict) and "aux_digest" in obj["release"]):
        raise Rejected("ambiguous auxiliary JSON")
    if duplicates and isinstance(obj, dict) and ("scan_digest" in obj or "observed_scan" in obj or isinstance(obj.get("release"), dict) and "scan_digest" in obj["release"]):
        raise Rejected("ambiguous scan JSON")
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
    try:
        validate_fx_release(v)
    except (TypeError, ValueError, OverflowError) as e:
        raise Rejected("invalid optional FX envelope") from e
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


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def _listing(row, symbol, day):
    """Exact chart-bound listing only; a ticker string is not identity."""
    m = row.get("source_identity")
    if not isinstance(m, dict) or m.get("kind") != "yahoo_chart_listing" or (
            m.get("symbol") != symbol or m.get("currency") != "USD" or
            m.get("exchangeTimezoneName") != "America/New_York" or m.get("instrumentType") != "EQUITY"):
        return None
    code, name = m.get("exchangeName"), m.get("fullExchangeName")
    if type(code) is not str or type(name) is not str:
        return None
    expected = LISTINGS.get((code, name))
    if expected is None or row.get("currency") != "USD" or (row.get("mic"), row.get("exchange")) != expected:
        return None
    if row.get("identity") != {"ticker": symbol, "currency": "USD", "mic": expected[0],
                               "src": row.get("src"), "url": row.get("url"), "as_of": day, "verified": True}:
        return None
    return expected


def _dated_row(row, symbol, asof, *, need_listing=False):
    """Provenance of a prior Yahoo observation without inventing identity/time."""
    day = source_day(row)
    if not day or row.get("t") != symbol or row.get("kind") not in ("current", "close") or (
            RETAINED_FIELDS & row.keys()) or row.get("src") != "Yahoo Finance (batch, delayed)" or (
            row.get("url") != f"https://finance.yahoo.com/quote/{symbol}"):
        return False
    try:
        value = row.get("price")
        received = timestamp(row.get("received_at"))
        if type(value) not in (float, int) or not math.isfinite(value) or value <= 0 or received > asof:
            return False
        if day > received.astimezone(NY).date().isoformat():
            return False
        if row.get("kind") == "current" and day != received.astimezone(NY).date().isoformat():
            return False
        d = date.fromisoformat(day)
        if regular_close(datetime(d.year,d.month,d.day,12,tzinfo=NY)) is None:
            return False
        identity_fields = ("source_identity", "identity", "currency", "mic", "exchange")
        if (need_listing or any(k in row for k in identity_fields)) and not _listing(row, symbol, day):
            return False
        return True
    except (Rejected, TypeError, ValueError, OverflowError):
        return False


def _archive(old_dir, latest):
    """Verify the sidecar read from the same leased tree, not a new request."""
    path = old_dir / QUARANTINE
    release = latest.get("release", {}) if latest else {}
    if not isinstance(release, dict):
        raise Rejected("invalid quote quarantine")
    bound = release.get("quarantine_digest")
    if not path.exists() and not path.is_symlink():
        if bound is not None:
            raise Rejected("invalid quote quarantine")
        return None
    obj = read(path)
    records = obj.get("records")
    if (obj.keys() != ARCHIVE_KEYS or obj.get("v") != 1 or not latest or
            obj.get("generated_at") != latest.get("generated_at") or
            not isinstance(records, dict) or not isinstance(latest.get("quotes"), dict) or
            records.keys() & latest["quotes"].keys() or len(records) > MAX_QUARANTINE or
            _digest(records) != obj.get("digest") or bound != obj.get("digest")):
        raise Rejected("invalid quote quarantine")
    for sym, row in records.items():
        if not _dated_row(row, sym, timestamp(obj["generated_at"])):
            raise Rejected("invalid quote quarantine")
    return obj


def quarantine_payload(new, stat, old, archive):
    """Recompute on every lease. Prior rows are never copied into latest.quotes.

    Missing symbols also retain a monotonic floor, so an omitted ticker cannot
    return later with an older source day and bypass the source-day guard.
    """
    previous = old.get("quotes")
    if not isinstance(previous, dict):
        if archive is not None:
            raise Rejected("invalid quote quarantine")
        return new, stat, None
    carried = archive["records"] if archive is not None else {}
    baseline = {**previous, **carried}
    drop = {}
    saved = {}
    old_at = timestamp(old["generated_at"])
    new_at = timestamp(new["generated_at"])
    collection_day = (timestamp(new["started_at"]).astimezone(NY).date().isoformat()
                      if new.get("started_at") is not None else None)
    # A known source-day floor persists even if a symbol disappears. Legacy
    # undated rows never create a floor and never populate the archive.
    for sym, prior in baseline.items():
        day = source_day(prior)
        if day is None:
            continue
        row = new["quotes"].get(sym)
        after = source_day(row)
        reason = ("source_day_missing" if row is None else
                  "source_day_unknown" if after is None else
                  "source_day_regression" if after < day else None)
        # Previously quarantined symbols recover only on validated chart
        # identity. A same-day fresh *receipt* without identity cannot recover.
        if reason is None and sym in carried:
            if (row.get("kind") != "current" or after != collection_day or
                    not _dated_row(row, sym, new_at, need_listing=True) or
                    (_listing(prior, sym, day) is not None and
                     _listing(row, sym, after) != _listing(prior, sym, day))):
                reason = "source_identity_unknown"
        if reason is None:
            continue
        if not _dated_row(prior, sym, old_at):
            # Keep original diagnosis for legacy/minimal observations where
            # a last-good provenance cannot be validated for safe quarantine.
            raise Rejected("quote release would regress an observed source day",
                           {"known_day_regressions": int(reason == "source_day_regression"),
                            "unknown_day_regressions": int(reason == "source_day_unknown")})
        saved[sym] = prior
        if row is not None:
            drop[sym] = reason
    if not saved and archive is None:
        return new, stat, None
    counts = {"known_day_regressions": sum(x == "source_day_regression" for x in drop.values()),
              "unknown_day_regressions": sum(x == "source_day_unknown" for x in drop.values())}
    diag = new.get("diagnostics")
    if not isinstance(diag, dict) or new.get("started_at") is None or len(saved) > MAX_QUARANTINE:
        raise Rejected("quote release would regress an observed source day", counts)
    eligible, minimum = diag.get("eligible"), diag.get("min_coverage")
    if (type(eligible) is not int or eligible <= 0 or type(minimum) is not int or
            minimum < max(3000, (eligible * 8 + 9) // 10)):
        raise Rejected("quote release would regress an observed source day", counts)
    admitted = {sym: q for sym, q in new["quotes"].items() if sym not in drop}
    session, ny = market_session(timestamp(new["started_at"]))
    today = ny.date().isoformat()
    # Refuse an independently malformed/future dated incoming observation.
    # The existing producer already guards its dates; don't silently certify
    # an invalid row by making a derived release.
    for sym, row in admitted.items():
        if source_day(row) is not None and not _dated_row(row, sym, new_at):
            raise Rejected("quote release would regress an observed source day", counts)
    current = sum(q.get("kind") == "current" and source_day(q) == today for q in admitted.values())
    if (len(admitted) < minimum or len(admitted)*5 < len(previous)*4 or
            session == "regular" and current < 3000):
        raise Rejected("quote release would regress an observed source day", counts)
    out, status = deepcopy(new), deepcopy(stat)
    obj = {"v": 1, "generated_at": new["generated_at"], "records": saved, "digest": _digest(saved)}
    out["release"].update(candidate_digest=new["release"]["digest"], quarantine_digest=obj["digest"],
                          digest=_digest(admitted))
    out["quotes"] = admitted
    # Missing is explicitly reported, never counted as current. Sidecar price
    # values are not in latest.json, status.json, Drive or market_hist.json.
    if not isinstance(out.get("missing"), list) or any(not isinstance(x, str) for x in out["missing"]):
        raise Rejected("invalid quote quarantine")
    out["missing"] = sorted(set(out["missing"]) | set(saved))
    genuine_yahoo = sum(source_day(q) is not None for q in admitted.values())
    out["n_quotes"], out["n_current"] = len(admitted), current
    out["diagnostics"].update(yahoo_quotes=genuine_yahoo,
        nasdaq_fallback_quotes=len(admitted)-genuine_yahoo, current_bar_count=current,
        genuine_quote_count=len(admitted), quarantine_count=len(saved), dropped_count=len(drop),
        **counts)
    if saved:
        if not isinstance(out.get("errors"), list):
            raise Rejected("invalid quote quarantine")
        out["errors"] = out["errors"] + ["source-day-quarantine: unavailable symbols omitted from quotes; last good kept separately"]
        out["status"] = "degraded"
    status.update(status=out["status"], n_quotes=out["n_quotes"], errors=out.get("errors", []),
                  diagnostics=out["diagnostics"], quarantine_digest=obj["digest"])
    try:
        if validate_scan_pair(new, stat):
            bind_scan(out, status, finalize_scan(new["observed_scan"], out))
            validate_scan_pair(out, status)
    except (TypeError, ValueError, KeyError, OverflowError) as e:
        raise Rejected("scan release/status mismatch") from e
    validate_quotes(out)
    return out, status, obj


def write_derived(directory, latest, stat, archive):
    if directory is None:
        raise Rejected("invalid quote quarantine")
    directory.mkdir()
    result = {}
    for name, obj in (("latest.json", latest), ("status.json", stat), (QUARANTINE, archive)):
        path = directory / name
        path.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
        result[name] = path
    return result


def validate_status(v):
    timestamp(v.get("generated_at"))
    if v.get("v") != 1 or type(v.get("collect_ok")) is not bool:
        raise Rejected("invalid status")
    try:
        validate_status_fx(v)
    except ValueError as e:
        raise Rejected("invalid optional FX status digest") from e
    try:
        validate_aux_status(v)
    except ValueError as e:
        raise Rejected("invalid optional auxiliary status digest") from e
    try:
        validate_scan_status(v)
    except ValueError as e:
        raise Rejected("invalid optional scan status digest") from e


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
    if not inputs.keys() <= FILES:
        raise Rejected("invalid quote quarantine")
    selected = dict(inputs)
    latest = new.get("latest.json")
    stat = new.get("status.json")
    history = new.get("market_hist.json")
    if stat is not None:
        validate_status(stat)
        if "quarantine_digest" in stat and (not stat["collect_ok"] or stat.get("publish_ok") is False):
            raise Rejected("invalid quote quarantine")
        previous = old.get("status.json")
        if previous and timestamp(stat["generated_at"]) < timestamp(previous["generated_at"]):
            # A stale attempt must not overwrite a newer release/status.
            selected = {n: p for n, p in selected.items() if n == "map.json"}
            latest = stat = history = None
    if latest is not None:
        validate_quotes(latest)
        if (any(k in latest["release"] for k in ("candidate_digest", "quarantine_digest")) or
                any(RETAINED_FIELDS & q.keys() or q.get("kind") == "retained" for q in latest["quotes"].values()) or
                stat is not None and "quarantine_digest" in stat):
            raise Rejected("invalid quote quarantine")
        if stat is None or not stat["collect_ok"] or stat.get("publish_ok") is False or stat["generated_at"] != latest["generated_at"] or stat.get("n_quotes") != latest.get("n_quotes") or stat.get("status") != latest.get("status"):
            raise Rejected("quote/status generation mismatch")
        try:
            validate_fx_pair(latest, stat)
        except (TypeError, ValueError, OverflowError) as e:
            raise Rejected("FX release/status mismatch") from e
        try:
            validate_aux_pair(latest, stat)
        except (TypeError, ValueError, OverflowError) as e:
            raise Rejected("auxiliary release/status mismatch") from e
        try:
            validate_scan_pair(latest, stat)
        except (TypeError, ValueError, KeyError, OverflowError) as e:
            raise Rejected("scan release/status mismatch") from e
        previous = old.get("latest.json")
        if previous is not None:
            old_at, new_at = timestamp(previous.get("generated_at")), timestamp(latest["generated_at"])
            if new_at >= old_at:
                archive = _archive(old_dir, previous)
                original = latest
                latest, stat, next_archive = quarantine_payload(latest, stat, previous, archive)
                if latest is not original:
                    selected.update(write_derived(derived_dir, latest, stat, next_archive))
                validate_source_day_progress(latest, previous)
            if new_at > old_at and isinstance(previous.get("quotes"), dict) and len(latest["quotes"]) * 5 < len(previous["quotes"]) * 4:
                raise Rejected("quote release loses substantial previous coverage")
            if new_at < old_at:
                selected = {n: p for n, p in selected.items() if n == "map.json"}
                latest = stat = history = None
            elif new_at == old_at and latest != previous:
                raise Rejected("conflicting quote payload at same time")
        else:
            _archive(old_dir, None)
    elif stat is not None and stat["collect_ok"] and stat.get("publish_ok") is not False:
        existing = old.get("latest.json")
        if not existing or existing.get("generated_at") != stat["generated_at"]:
            raise Rejected("success status without matching quote payload")
        if existing.get("release", {}).get("quarantine_digest") != stat.get("quarantine_digest"):
            raise Rejected("invalid quote quarantine")
        _archive(old_dir, existing)
        try:
            validate_fx_pair(existing, stat)
        except (TypeError, ValueError, OverflowError) as e:
            raise Rejected("FX release/status mismatch") from e
        try:
            validate_aux_pair(existing, stat)
        except (TypeError, ValueError, OverflowError) as e:
            raise Rejected("auxiliary release/status mismatch") from e
        try:
            validate_scan_pair(existing, stat)
        except (TypeError, ValueError, KeyError, OverflowError) as e:
            raise Rejected("scan release/status mismatch") from e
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
