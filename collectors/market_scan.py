"""GEORADAR whole-market scan (public market data only).

One request per exchange to the Nasdaq public screener: every listed US stock with
last price, change, volume, market cap, sector. No personal data, no ticker lists.
Output (when run directly): feed/market.json. Used as a module by quotes_feed.py.
"""
import json, os, re, sys, time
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
source = "Nasdaq public screener"


def num(s):
    if s in (None, "", "NA", "N/A"):
        return None
    try:
        return float(str(s).replace("$", "").replace(",", "").replace("%", ""))
    except ValueError:
        return None


def fetch(exch):
    for a in range(3):
        try:
            r = requests.get(URL, params={"tableonly": "true", "limit": "10000", "exchange": exch, "download": "true"},
                             headers=H, timeout=40)
            r.raise_for_status()
            return r.json()["data"]["rows"]
        except Exception as e:  # noqa: BLE001
            print(f"{exch} try {a+1}: {type(e).__name__} {e}", file=sys.stderr)
            last = type(e).__name__
            time.sleep(5)
    notes.append(f"nasdaq screener {exch}: {last}")
    return []


def parse_symdir(text, exch=None):
    """Rows of a symbol directory file: common stocks only, no ETFs, test issues, warrants, units, preferreds."""
    codes = {"N": "nyse", "A": "amex", "P": "arca", "Z": "bats", "V": "iex"}
    lines = [x.split("|") for x in text.splitlines() if "|" in x]
    head, out = lines[0], []
    for x in lines[1:]:
        r = dict(zip(head, x))
        sym = (r.get("Symbol") or r.get("ACT Symbol") or "").strip()
        if not sym or sym.startswith("File Creation") or r.get("Test Issue") != "N" or r.get("ETF") == "Y":
            continue
        if "$" in sym or SKIP.search(r.get("Security Name") or ""):
            continue
        # price None: the quote must come from Yahoo; market cap and sector are unknown here, not zero
        out.append([sym.replace(".", "/"), None, None, None, None, None, "", "", exch or codes.get(r.get("Exchange"), "other")])
    return out


def symdir():
    rows = []
    for name, exch in (("nasdaqlisted.txt", "nasdaq"), ("otherlisted.txt", None)):
        try:
            r = requests.get(SYMDIR + name, headers={"User-Agent": H["User-Agent"]}, timeout=40)
            r.raise_for_status()
            rows += parse_symdir(r.text, exch)
        except Exception as e:  # noqa: BLE001
            print(f"symdir {name}: {type(e).__name__} {e}", file=sys.stderr)
            notes.append(f"symbol directory {name}: {type(e).__name__}")
    return rows


def scan():
    """[[sym, price, chg_pct, chg, vol, mcap, sector, industry, exch], ...] for every listed US stock."""
    rows, seen = [], set()
    for ex in ("nasdaq", "nyse", "amex"):
        for r in fetch(ex):
            s = (r.get("symbol") or "").strip()
            if not s or s in seen:
                continue
            seen.add(s)
            rows.append([s, num(r.get("lastsale")), num(r.get("pctchange")), num(r.get("netchange")),
                         num(r.get("volume")), num(r.get("marketCap")), r.get("sector") or "",
                         r.get("industry") or "", ex])
        if ex == "nasdaq" and not rows:
            break  # the host is not answering: do not wait for the other two exchanges
    if len(rows) >= 3000:
        return rows
    global source
    extra = [r for r in symdir() if r[0] not in seen]
    if extra:
        source = "Nasdaq Trader symbol directory (screener unavailable: no market cap or sector)"
    return rows + extra


if __name__ == "__main__":
    rows = scan()
    os.makedirs("feed", exist_ok=True)
    out = {"ts": NOW, "src": "api.nasdaq.com screener (delayed)", "n": len(rows),
           "cols": ["sym", "price", "chg_pct", "chg", "vol", "mcap", "sector", "industry", "exch"], "rows": rows}
    json.dump(out, open("feed/market.json", "w"), separators=(",", ":"))
    print(f"market.json: {len(rows)} symbols")
    sys.exit(0 if len(rows) > 3000 else 1)
