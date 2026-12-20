"""GEORADAR whole-market scan (public market data only).

One request per exchange to the Nasdaq public screener: every listed US stock with
last price, change, volume, market cap, sector. No personal data, no ticker lists.
Output (when run directly): feed/market.json. Used as a module by quotes_feed.py.
"""
import json, os, sys, time
from datetime import datetime, timezone
import requests

H = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36",
     "Accept": "application/json, text/plain, */*", "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
URL = "https://api.nasdaq.com/api/screener/stocks"
NOW = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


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
            time.sleep(5)
    return []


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
    return rows


if __name__ == "__main__":
    rows = scan()
    os.makedirs("feed", exist_ok=True)
    out = {"ts": NOW, "src": "api.nasdaq.com screener (delayed)", "n": len(rows),
           "cols": ["sym", "price", "chg_pct", "chg", "vol", "mcap", "sector", "industry", "exch"], "rows": rows}
    json.dump(out, open("feed/market.json", "w"), separators=(",", ":"))
    print(f"market.json: {len(rows)} symbols")
    sys.exit(0 if len(rows) > 3000 else 1)
