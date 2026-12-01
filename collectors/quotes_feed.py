"""GEORADAR quotes feed.

Collects market data from free sources and writes feed/latest.json:
  - portfolio + watch tickers: regular / pre / post price with source time (Yahoo),
    cross-checked against Finnhub /quote when FINNHUB_API_KEY is set;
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

PORTFOLIO = ["INTC", "MBLY", "QBTS", "INFQ", "PDYN", "RCAT", "SPCX"]
WATCH = ["IONQ", "RGTI", "QUBT", "KTOS", "AVAV", "RKLB", "ASTS", "LUNR", "PLTR", "NVDA", "TSM",
         "ACHR", "JOBY", "UMAC", "ONDS", "BBAI", "SOUN", "OKLO", "SMR"]
INDICES = {
    "Nasdaq": "^IXIC", "S&P 500": "^GSPC", "VIX": "^VIX", "US10Y": "^TNX",
    "DXY": "DX-Y.NYB", "Gold": "GC=F", "Brent": "BZ=F", "SOX": "^SOX",
}
ETFS = ["QTUM", "UFO", "ITA", "SOXX", "IGV", "CIBR", "BOTZ", "URA", "REMX",
        "XLK", "XLE", "XLF", "XLI", "XLV", "XLY", "XLU", "XLRE", "XBI",
        "IWM", "EIS", "EWT", "FXI", "GDX"]

FINNHUB_KEY = os.environ.get("FINNHUB_API_KEY", "")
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


def finnhub(t):
    if not FINNHUB_KEY:
        return None
    try:
        r = requests.get("https://finnhub.io/api/v1/quote",
                         params={"symbol": t, "token": FINNHUB_KEY}, timeout=10)
        j = r.json()
        if j.get("c"):
            return {"price": j["c"], "ts": iso(j.get("t"))}
    except Exception as e:  # noqa: BLE001
        errors.append(f"finnhub {t}: {type(e).__name__}")
    return None


def stock(t):
    try:
        i = yf.Ticker(t).info
    except Exception as e:  # noqa: BLE001
        errors.append(f"yahoo {t}: {type(e).__name__}")
        missing.append(t)
        return None
    price = i.get("regularMarketPrice")
    if price is None:
        missing.append(t)
        return None
    q = {
        "t": t,
        "name": i.get("shortName"),
        "exchange": i.get("exchange"),
        "state": i.get("marketState"),
        "price": rnd(price),
        "chg": rnd(i.get("regularMarketChange")),
        "chg_pct": rnd(i.get("regularMarketChangePercent"), 3),
        "prev_close": rnd(i.get("regularMarketPreviousClose")),
        "ts": iso(i.get("regularMarketTime")),
        "volume": i.get("regularMarketVolume"),
        "avg_vol_3m": i.get("averageDailyVolume3Month"),
        "mcap": i.get("marketCap"),
        "src": "Yahoo Finance",
        "url": f"https://finance.yahoo.com/quote/{t}",
    }
    if i.get("preMarketPrice"):
        q["pre"] = {"price": rnd(i["preMarketPrice"]),
                    "chg_pct": rnd(i.get("preMarketChangePercent"), 3),
                    "ts": iso(i.get("preMarketTime"))}
    if i.get("postMarketPrice"):
        q["post"] = {"price": rnd(i["postMarketPrice"]),
                     "chg_pct": rnd(i.get("postMarketChangePercent"), 3),
                     "ts": iso(i.get("postMarketTime"))}
    if q["volume"] and q["avg_vol_3m"]:
        q["rvol"] = round(q["volume"] / q["avg_vol_3m"], 2)
    fh = finnhub(t)
    if fh:
        q["check"] = {"src": "Finnhub", **fh,
                      "diff_pct": round(abs(fh["price"] - price) / price * 100, 3)}
    return q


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


def main():
    t0 = time.time()
    quotes = {}
    for t in PORTFOLIO + WATCH:
        q = stock(t)
        if q:
            quotes[t] = q
    idx_raw = batch_changes(list(INDICES.values()))
    indices = {k: {**idx_raw[s], "symbol": s} for k, s in INDICES.items() if s in idx_raw}
    etfs = batch_changes(ETFS)
    fx = usdils()
    pf_ok = sum(1 for t in PORTFOLIO if t in quotes)
    feed = {
        "v": 1,
        "generated_at": NOW.isoformat().replace("+00:00", "Z"),
        "elapsed_s": round(time.time() - t0, 1),
        "portfolio_ok": f"{pf_ok}/{len(PORTFOLIO)}",
        "quotes": quotes,
        "indices": indices,
        "etfs": etfs,
        "usdils": fx,
        "missing": sorted(set(missing)),
        "errors": errors,
        "sources": ["Yahoo Finance (yfinance)", "Finnhub /quote (cross-check)",
                    "Bank of Israel PublicApi"],
    }
    os.makedirs("feed", exist_ok=True)
    with open("feed/latest.json", "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, indent=1)
    print(json.dumps({k: feed[k] for k in ("generated_at", "elapsed_s", "portfolio_ok", "missing", "errors")},
                     ensure_ascii=False))
    print({t: (q["price"], q.get("chg_pct"), q.get("check", {}).get("diff_pct")) for t, q in quotes.items()})
    if pf_ok == 0:
        raise SystemExit("no portfolio quotes")


if __name__ == "__main__":
    main()
