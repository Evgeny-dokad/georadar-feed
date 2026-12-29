"""GEORADAR US listed-stock scan (public market data only).

Bounded requests per exchange to the Nasdaq public screener: listed US stocks with
last price, change, volume, market cap, sector. No personal data, no ticker lists.
Output (when run directly): feed/market.json. Used as a module by quotes_feed.py.
"""
import hashlib, json, math, os, re, sys, time
from datetime import datetime, timezone
import requests

H = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
     "Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
URL = "https://api.nasdaq.com/api/screener/stocks"
NOW = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
# Fallback universe: official Nasdaq Trader symbol directory (symbols only, no prices).
SYMDIR = "https://www.nasdaqtrader.com/dynamic/SymDir/"
SKIP = re.compile(r"warrant|\bright|\bunits?\b|preferred|preference|\bnotes?\b|debenture|\btest\b|\bfund\b|\betn\b", re.I)
notes = []  # human-readable failures, copied into the feed's "errors"
SCREENER_SOURCE = "Nasdaq public screener"
source = SCREENER_SOURCE

# Source coverage is a set of observed candidate rows, not a census.
# The provider stock endpoint and the directory ETF/test flags do not prove
# common-stock identity or a complete US listing denominator.
EXCHANGES = {"N": "nyse", "A": "amex", "P": "arca", "Z": "bats", "V": "iex"}
SYMBOL = re.compile(r"^[A-Z][A-Z0-9]{0,15}(?:[./-][A-Z0-9]{1,5})?$")
coverage = {}
# Exact rows returned by this scan only; not inferred from the source label.
_row_origins = {}


def is_directory_row(row):
    """True only for an exact admitted directory fallback row in the last scan."""
    if not isinstance(row, (list, tuple)) or len(row) != 9 or not ticker(row[0]):
        return False
    if row[8] not in ("nasdaq", *EXCHANGES.values()) or row[1] is not None:
        return False
    return _row_origins.get(row[0]) == ("directory", tuple(row))


def count(stats, key, field, n=1):
    row = stats.setdefault(key, {})
    row[field] = row.get(field, 0) + n


def ticker(raw):
    return raw if isinstance(raw, str) and SYMBOL.fullmatch(raw) else None


def checked_symbol(raw):
    # Existing directory/Yahoo convention, not an inferred security identity.
    s = ticker(raw)
    return s.replace(".", "/") if s else None


def num(s):
    if s in (None, "", "NA", "N/A"):
        return None
    try:
        v = float(str(s).replace("$", "").replace(",", "").replace("%", ""))
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def fetch(exch):
    for a in range(3):
        try:
            r = requests.get(URL, params={"tableonly": "true", "limit": "10000", "exchange": exch, "download": "true"},
                             headers=H, timeout=40)
            r.raise_for_status()
            rows = r.json()["data"]["rows"]
            # A successful HTTP response can still omit an entire exchange.
            if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
                raise ValueError("empty or malformed screener rows")
            return rows
        except Exception as e:  # noqa: BLE001
            print(f"{exch} try {a+1}: {type(e).__name__} {e}", file=sys.stderr)
            last = type(e).__name__
            time.sleep(5)
    notes.append(f"nasdaq screener {exch}: {last}")
    return []


class SymdirError(ValueError):
    """Bounded stable reason for directory rejection; never echo response text."""


def directory_reply_evidence(response):
    """Diagnostic only: classify the received public response without exposing it."""
    raw = getattr(response, "content", None)
    if isinstance(raw, bytes):
        data = raw
    else:
        value = getattr(response, "text", "")
        data = value.encode("utf-8", errors="replace") if isinstance(value, str) else b""
    prefix = data[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    kind = ("empty" if not data.strip() else "html" if prefix.startswith(b"<")
            else "json" if prefix.startswith((b"{", b"["))
            else "pipe-text" if b"|" in prefix else "other")
    return "bytes=%d sha256=%s format=%s" % (len(data), hashlib.sha256(data).hexdigest(), kind)


def directory_text(response):
    # A standard UTF-8 BOM is an encoding marker, not a header column.
    # requests.text can decode it as Latin-1 when no charset is declared.
    # Preserve prior response decoding in every other case.
    raw = getattr(response, "content", None)
    if isinstance(raw, bytes) and raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SymdirError("invalid-utf8-bom") from exc
    text = response.text
    if not isinstance(text, str):
        raise SymdirError("nontext-response")
    return text.removeprefix("\ufeff")


def parse_symdir(text, exch=None, stats=None):
    """Admit directory candidates only with explicit supported exchange and flags.

    Security-name exclusion is a heuristic, not proof of common-stock type.
    Keep the existing dot-to-slash transport spelling; never invent a listing.
    """
    stats = {} if stats is None else stats
    if exch is not None and exch != "nasdaq":
        raise SymdirError("unsupported-directory-exchange")
    lines = [x.split("|") for x in text.splitlines() if x.strip()]
    if not lines:
        raise SymdirError("empty-directory")
    head, out = lines[0], []
    required = {"Security Name", "Test Issue", "ETF"}
    if len(set(head)) != len(head):
        raise SymdirError("duplicate-header")
    if not required.issubset(head) or not ({"Symbol", "ACT Symbol"} & set(head)) or (exch is None and "Exchange" not in head):
        raise SymdirError("missing-required-header")
    for x in lines[1:]:
        # Nasdaq's documented file-creation trailer is not an issue row.
        if x[0].startswith("File Creation Time"):
            continue
        r = dict(zip(head, x))
        market = exch or EXCHANGES.get(r.get("Exchange"))
        key = "directory:" + (market or "unknown")
        count(stats, key, "input")
        if len(x) != len(head):
            count(stats, key, "malformed")
            continue
        if not market:
            count(stats, key, "unknown_exchange_rejected")
            continue
        flags = (r.get("Test Issue"), r.get("ETF"))
        if any(flag not in ("Y", "N") for flag in flags):
            count(stats, key, "unknown_flag_rejected")
            continue
        if "Y" in flags:
            count(stats, key, "excluded_type")
            continue
        raw = r.get("Symbol") or r.get("ACT Symbol")
        name = r.get("Security Name")
        if not raw or not isinstance(name, str) or not name.strip():
            count(stats, key, "malformed")
            continue
        if "$" in raw or SKIP.search(name):
            count(stats, key, "excluded_type")
            continue
        sym = checked_symbol(raw)
        if not sym or (r.get("Symbol") and r.get("ACT Symbol") and checked_symbol(r["ACT Symbol"]) != sym):
            count(stats, key, "malformed")
            continue
        count(stats, key, "admitted_candidates")
        count(stats, key, "type_unverified_admitted")
        count(stats, key, "missing_market_cap")
        count(stats, key, "missing_sector")
        out.append([sym, None, None, None, None, None, "", "", market])
    return out


def symdir():
    rows = []
    for name, exch in (("nasdaqlisted.txt", "nasdaq"), ("otherlisted.txt", None)):
        r = None
        try:
            r = requests.get(SYMDIR + name, headers={"User-Agent": H["User-Agent"]}, timeout=40)
            r.raise_for_status()
            stats = {}
            parsed = parse_symdir(directory_text(r), exch, stats)
            for key, counts in stats.items():
                for field, value in counts.items():
                    count(coverage.setdefault("sources", {}), key, field, value)
            rejected = sum(counts.get(field, 0) for counts in stats.values()
                           for field in ("malformed", "unknown_exchange_rejected", "unknown_flag_rejected"))
            if rejected:
                notes.append(f"symbol directory {name}: {rejected} malformed or unknown rows excluded")
            if not parsed:
                raise SymdirError("no-eligible-rows")
            rows += parsed
        except SymdirError as e:
            # Publish bounded reason and public response fingerprint in status.json.
            # A malformed/HTML response is still rejected, no bypass or retry.
            detail = f"{e}; {directory_reply_evidence(r)}" if r is not None else str(e)
            print(f"symdir {name}: {detail}", file=sys.stderr)
            notes.append(f"symbol directory {name}: {detail}")
        except Exception as e:  # noqa: BLE001
            # Transport exception text can include URLs or arbitrary response content.
            print(f"symdir {name}: {type(e).__name__}", file=sys.stderr)
            notes.append(f"symbol directory {name}: {type(e).__name__}")
    return rows


def scan():
    """Best available listing candidates; thresholds are not market completeness."""
    global source
    source = SCREENER_SOURCE
    notes.clear()
    coverage.clear()
    _row_origins.clear()
    coverage.update({"market_denominator": None, "complete_market_verified": False,
                     "sources": {}, "duplicate_rows": 0, "conflicting_tickers": 0})
    rows, blocked = {}, set()
    incomplete = False

    def admit(row, origin):
        # Directory dots already use the established slash transport spelling.
        # Join for duplicate suppression only; a conflicting exchange disqualifies
        # the candidate rather than claiming the first source proved identity.
        key = checked_symbol(row[0])
        if key in blocked:
            coverage["duplicate_rows"] += 1
            count(coverage["sources"], origin + ":" + row[8], "duplicate_rows")
            return False
        if key in rows:
            coverage["duplicate_rows"] += 1
            count(coverage["sources"], origin + ":" + row[8], "duplicate_rows")
            if rows[key][0][8] != row[8]:
                prior, prior_origin = rows[key]
                count(coverage["sources"], prior_origin + ":" + prior[8], "conflict_revoked")
                count(coverage["sources"], origin + ":" + row[8], "listing_conflict")
                del rows[key]
                blocked.add(key)
                coverage["conflicting_tickers"] += 1
            return False
        rows[key] = (row, origin)
        return True

    def finish():
        counts = {}
        for row, origin in rows.values():
            _row_origins[row[0]] = (origin, tuple(row))
            count(counts, origin + ":" + row[8], "unique_admitted")
        coverage["unique_admitted_by_source_exchange"] = counts
        coverage["unique_admitted"] = len(rows)
        if coverage["conflicting_tickers"]:
            notes.append(f"market universe: {coverage['conflicting_tickers']} conflicting listing candidates excluded")
        return [row for row, _ in rows.values()]

    for ex in ("nasdaq", "nyse", "amex"):
        key = "screener:" + ex
        unique = 0
        for r in fetch(ex):
            count(coverage["sources"], key, "input")
            # The stock screener endpoint has no explicit issue-type proof in
            # its stock row contract; an absent field never proves common stock.
            if not isinstance(r, dict) or not ticker(r.get("symbol")):
                count(coverage["sources"], key, "malformed")
                continue
            s = r["symbol"]
            cap, sector = num(r.get("marketCap")), r.get("sector") or ""
            count(coverage["sources"], key, "admitted_candidates")
            count(coverage["sources"], key, "type_unverified_admitted")
            if cap is None:
                count(coverage["sources"], key, "missing_market_cap")
            if not sector:
                count(coverage["sources"], key, "missing_sector")
            row = [s, num(r.get("lastsale")), num(r.get("pctchange")), num(r.get("netchange")),
                   num(r.get("volume")), cap, sector, r.get("industry") or "", ex]
            unique += int(admit(row, "screener"))
        malformed = coverage["sources"].get(key, {}).get("malformed", 0)
        if malformed:
            notes.append(f"nasdaq screener {ex}: {malformed} malformed rows excluded")
        if not unique:
            incomplete = True
            notes.append(f"nasdaq screener {ex}: no unique eligible rows")
            if ex == "nasdaq":
                break  # the host is not answering: do not wait for the other two exchanges
    if len(rows) >= 3000 and not incomplete:
        return finish()
    if len(rows) < 3000:
        notes.append("nasdaq screener: fewer than 3000 unique eligible rows")
    # Preserve the existing bounded fallback request budget.
    for row in symdir():
        if admit(row, "directory"):
            source = "Nasdaq Trader symbol directory (screener incomplete: directory-only rows have no market cap or sector)"
    return finish()


if __name__ == "__main__":
    rows = scan()
    os.makedirs("feed", exist_ok=True)
    out = {"ts": NOW, "src": f"{source} (prices delayed where available)", "n": len(rows), "coverage": coverage,
           "cols": ["sym", "price", "chg_pct", "chg", "vol", "mcap", "sector", "industry", "exch"], "rows": rows}
    json.dump(out, open("feed/market.json", "w"), separators=(",", ":"))
    print(f"market.json: {len(rows)} symbols")
    sys.exit(0 if len(rows) > 3000 else 1)

