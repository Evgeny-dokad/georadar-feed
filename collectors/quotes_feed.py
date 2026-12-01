"""GEORADAR quotes feed.

Collects market data from free sources and writes feed/latest.json:
  - every listed US stock (~7,000, whole market, no personal ticker lists): last price,
    change, volume, market cap from the Nasdaq public screener (delayed); relative volume
    from a rolling 30-day history kept in market_hist.json;
  - indices, sector ETFs (1d and 5d change);
  - USD/ILS: Bank of Israel official rate + Yahoo market rate.

No personal data (quantities, prices paid) is ever read or written here.
Every value carries its source and timestamp; anything missing is listed in "missing".
"""
import json
import os
import time
from datetime import datetime, timezone

import requests
import yfinance as yf
from zoneinfo import ZoneInfo

import market_scan

INDICES = {
    "Nasdaq": "^IXIC", "S&P 500": "^GSPC", "VIX": "^VIX", "US10Y": "^TNX",
    "DXY": "DX-Y.NYB", "Gold": "GC=F", "Brent": "BZ=F", "SOX": "^SOX",
}
ETFS = ["QTUM", "UFO", "ITA", "SOXX", "IGV", "CIBR", "BOTZ", "URA", "REMX",
        "XLK", "XLE", "XLF", "XLI", "XLV", "XLY", "XLU", "XLRE", "XBI",
        "IWM", "EIS", "EWT", "FXI", "GDX"]

NOW = datetime.now(timezone.utc)
missing, errors = [], []


def iso(ts):
    if not ts:
        return None
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat().replace("+00:00", "Z")


def rnd(x, n=4):
    try:
        return None if x is None else round(float(x), n)
    except (TypeError, ValueError):
        return None


def batch_changes(symbols):
    """1d and 5d % change from daily closes (one batch request)."""
    out = {}
    try:
        df = yf.download(symbols, period="10d", interval="1d", progress=False,
                         auto_adjust=False, group_by="ticker", threads=True)
    except Exception as e:  # noqa: BLE001
        errors.append(f"yahoo batch: {type(e).__name__}")
        return out
    for s in symbols:
        try:
            c = df[s]["Close"].dropna()
            if len(c) < 2:
                missing.append(s)
                continue
            last = float(c.iloc[-1])
            row = {"v": round(last, 4),
                   "chg": round((last / float(c.iloc[-2]) - 1) * 100, 3),
                   "date": str(c.index[-1].date())}
            if len(c) >= 6:
                row["chg5"] = round((last / float(c.iloc[-6]) - 1) * 100, 3)
            out[s] = row
        except Exception:  # noqa: BLE001
            missing.append(s)
    return out


def usdils():
    fx = {}
    try:
        r = requests.get("https://boi.org.il/PublicApi/GetExchangeRates", timeout=15)
        for x in r.json().get("exchangeRates", []):
            if x.get("key") == "USD":
                fx["boi"] = {"price": x.get("currentExchangeRate"),
                             "chg_pct": x.get("currentChange"),
                             "ts": x.get("lastUpdate"),
                             "src": "Bank of Israel (שער יציג)",
                             "url": "https://www.boi.org.il/en/economic-roles/financial-markets/exchange-rates/"}
    except Exception as e:  # noqa: BLE001
        errors.append(f"boi: {type(e).__name__}")
    try:
        i = yf.Ticker("ILS=X").info
        if i.get("regularMarketPrice"):
            fx["market"] = {"price": rnd(i["regularMarketPrice"]),
                            "chg_pct": rnd(i.get("regularMarketChangePercent"), 3),
                            "ts": iso(i.get("regularMarketTime")),
                            "src": "Yahoo Finance (ILS=X)",
                            "url": "https://finance.yahoo.com/quote/ILS=X"}
    except Exception as e:  # noqa: BLE001
        errors.append(f"yahoo ILS=X: {type(e).__name__}")
    if not fx:
        missing.append("USDILS")
    return fx


def session_ny():
    ny = NOW.astimezone(ZoneInfo("America/New_York"))
    if ny.weekday() >= 5:
        return "closed", ny
    hm = ny.hour * 60 + ny.minute
    if 240 <= hm < 570:
        return "pre", ny
    if 570 <= hm < 960:
        return "regular", ny
    if 960 <= hm < 1200:
        return "post", ny
    return "closed", ny


def load_hist():
    repo = os.environ.get("GITHUB_REPOSITORY", "Evgeny-dokad/georadar-feed")
    try:
        r = requests.get(f"https://raw.githubusercontent.com/{repo}/feed/market_hist.json", timeout=30)
        if r.status_code == 200:
            return r.json()
    except Exception as e:  # noqa: BLE001
        errors.append(f"hist load: {type(e).__name__}")
    return {"dates": [], "v": {}, "c": {}}


def main():
    t0 = time.time()
    os.makedirs("feed", exist_ok=True)
    sess, ny = session_ny()
    scan = market_scan.scan()
    ts = NOW.isoformat().replace("+00:00", "Z")
    hist = load_hist()
    quotes = {}
    for sym, price, chg_pct, chg, vol, mcap, sector, industry, exch in scan:
        if price is None:
            continue
        q = {"t": sym, "price": price, "chg": chg, "chg_pct": chg_pct, "volume": vol, "mcap": mcap,
             "ts": ts, "session": sess, "src": "Nasdaq screener (delayed)",
             "url": f"https://www.nasdaq.com/market-activity/stocks/{sym.lower()}"}
        vs = [v for v in hist["v"].get(sym, []) if v]
        if vol and len(vs) >= 10:
            q["rvol"] = round(vol / (sum(vs) / len(vs)), 2)
            q["rvol_days"] = len(vs)
        quotes[sym] = q
    # Daily close history: written once per trading day after the close.
    day = ny.date().isoformat()
    if sess in ("post", "closed") and ny.weekday() < 5 and ny.hour >= 16 and day not in hist["dates"] and len(quotes) > 3000:
        hist["dates"] = (hist["dates"] + [day])[-30:]
        n = len(hist["dates"])
        for sym, q in quotes.items():
            hist["v"][sym] = ([*hist["v"].get(sym, [])] + [q["volume"]])[-n:]
            hist["c"][sym] = ([*hist["c"].get(sym, [])] + [q["price"]])[-n:]
        with open("feed/market_hist.json", "w") as f:
            json.dump(hist, f, separators=(",", ":"))
    idx_raw = batch_changes(list(INDICES.values()))
    indices = {k: {**idx_raw[s], "symbol": s} for k, s in INDICES.items() if s in idx_raw}
    etfs = batch_changes(ETFS)
    fx = usdils()
    feed = {
        "v": 2,
        "generated_at": ts,
        "elapsed_s": round(time.time() - t0, 1),
        "session": sess,
        "delay_note": "Prices are delayed (Nasdaq screener ~15 min in session); not real-time.",
        "n_quotes": len(quotes),
        "hist_days": len(hist["dates"]),
        "quotes": quotes,
        "indices": indices,
        "etfs": etfs,
        "usdils": fx,
        "missing": sorted(set(missing)),
        "errors": errors,
        "sources": ["Nasdaq public screener (whole US market)", "Yahoo Finance (indices, ETFs)",
                    "Bank of Israel PublicApi"],
    }
    with open("feed/latest.json", "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({k: feed[k] for k in ("generated_at", "elapsed_s", "session", "n_quotes", "hist_days", "missing", "errors")},
                     ensure_ascii=False))
    if len(quotes) < 3000:
        raise SystemExit("market scan too small")


if __name__ == "__main__":
    main()
