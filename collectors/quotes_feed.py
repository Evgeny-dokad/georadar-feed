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
import hashlib
import math
import json
import os
import time
from datetime import date, datetime, timezone

import requests
import yfinance as yf
from zoneinfo import ZoneInfo

import market_scan
from publish_feed import history_dates, verified_history_dates, append_verified_day

INDICES = {
    "Nasdaq": "^IXIC", "S&P 500": "^GSPC", "VIX": "^VIX", "US10Y": "^TNX",
    "DXY": "DX-Y.NYB", "Gold": "GC=F", "Brent": "BZ=F", "SOX": "^SOX",
}
ETFS = ["QTUM", "UFO", "ITA", "SOXX", "IGV", "CIBR", "BOTZ", "URA", "REMX",
        "XLK", "XLE", "XLF", "XLI", "XLV", "XLY", "XLU", "XLRE", "XBI",
        "IWM", "EIS", "EWT", "FXI", "GDX"]

NOW = datetime.now(timezone.utc)
missing, errors = [], []


def utcnow():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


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
                   "received_at": utcnow(), "source_at": str(c.index[-1].date()), "source_at_kind": "bar_date",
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
                             "ts": x.get("lastUpdate"), "received_at": utcnow(), "source_at": x.get("lastUpdate"),
                             "src": "Bank of Israel (שער יציג)",
                             "url": "https://www.boi.org.il/en/economic-roles/financial-markets/exchange-rates/"}
    except Exception as e:  # noqa: BLE001
        errors.append(f"boi: {type(e).__name__}")
    try:
        i = yf.Ticker("ILS=X").info
        if i.get("regularMarketPrice"):
            fx["market"] = {"price": rnd(i["regularMarketPrice"]),
                            "chg_pct": rnd(i.get("regularMarketChangePercent"), 3),
                            "ts": iso(i.get("regularMarketTime")), "source_at": iso(i.get("regularMarketTime")), "received_at": utcnow(),
                            "src": "Yahoo Finance (ILS=X)",
                            "url": "https://finance.yahoo.com/quote/ILS=X"}
    except Exception as e:  # noqa: BLE001
        errors.append(f"yahoo ILS=X: {type(e).__name__}")
    if not fx:
        missing.append("USDILS")
    return fx


def yahoo_batch(symbols, chunk=400):
    """Last daily bar for every symbol (today's bar is live-updating, delayed) in chunks."""
    out = {}
    ysym = {s: s.replace("/", "-").replace("^", "-P") for s in symbols}
    rev = {v: k for k, v in ysym.items()}
    ys = list(rev)
    for i in range(0, len(ys), chunk):
        part = ys[i:i + chunk]
        df = None
        for attempt in range(2):  # bounded retry with backoff; failures stay visible in "errors"
            try:
                df = yf.download(part, period="5d", interval="1d", progress=False, group_by="ticker",
                                 threads=True, auto_adjust=False)
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 1:
                    errors.append(f"yahoo batch {i}: {type(e).__name__}")
                else:
                    time.sleep(10)
        if df is None:
            continue
        receipt = utcnow()
        for y in part:
            try:
                d = df[y][["Close", "Volume"]].dropna()
                if len(d) < 2:
                    continue
                last, prev = float(d["Close"].iloc[-1]), float(d["Close"].iloc[-2])
                out[rev[y]] = {"price": round(last, 4), "prev_close": round(prev, 4),
                               "chg": round(last - prev, 4), "chg_pct": round((last / prev - 1) * 100, 3),
                               "volume": float(d["Volume"].iloc[-1]), "date": str(d.index[-1].date()), "received_at": receipt}
            except Exception:  # noqa: BLE001
                pass
    return out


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
            h = r.json()
            history_dates(h)
            verified_history_dates(h)
            return h
        errors.append(f"hist load: HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001
        errors.append(f"hist load: {type(e).__name__}")
    return None  # Do not replace a previously published history after unavailable input.


def main():
    t0 = time.time()
    os.makedirs("feed", exist_ok=True)
    sess, ny = session_ny()
    scan = market_scan.scan()
    scan_received_at = utcnow()
    errors.extend(market_scan.notes)
    listed_only = {r[0] for r in scan if r[1] is None and market_scan.source.startswith("Nasdaq Trader")}
    ts = NOW.isoformat().replace("+00:00", "Z")
    hist = load_hist()
    quotes = {}
    # 1) Current prices: Yahoo daily bars in batches (today's bar updates during the session).
    yq = yahoo_batch([r[0] for r in scan if r[1] is not None or r[0] in listed_only])
    # Second pass for listed operating companies Yahoo skipped in the big batch (rate limits).
    retry = [r[0] for r in scan if r[0] not in yq and (r[0] in listed_only or (r[1] is not None and (r[5] or 0) >= 5e7))
             and not any(c in r[0] for c in "^/.")]
    if retry:
        time.sleep(20)
        yq.update(yahoo_batch(retry, chunk=50))
    for sym, price, chg_pct, chg, vol, mcap, sector, industry, exch in scan:
        y = yq.get(sym)
        if y:
            try:
                if date.fromisoformat(y["date"]) > ny.date():
                    errors.append("yahoo source date: future bar")
                    continue
            except (ValueError, TypeError):
                errors.append("yahoo source date: malformed bar")
                continue
            q = {"t": sym, "price": y["price"], "chg": y["chg"], "chg_pct": y["chg_pct"], "volume": y["volume"],
                 "prev_close": y["prev_close"], "mcap": mcap, "bar_date": y["date"], "ts": ts,
                 "received_at": y["received_at"], "source_at": y["date"], "source_at_kind": "bar_date",
                 "kind": "current" if y["date"] == ny.date().isoformat() else "close",
                 "session": sess, "src": "Yahoo Finance (batch, delayed)",
                 "url": f"https://finance.yahoo.com/quote/{sym}"}
        elif price is not None:
            q = {"t": sym, "price": price, "chg": chg, "chg_pct": chg_pct, "volume": vol, "mcap": mcap,
                 "ts": ts, "received_at": scan_received_at, "source_at": None, "source_at_kind": "unknown",
                 "kind": "close", "session": sess,
                 "src": "Nasdaq screener (last close, not intraday)",
                 "url": f"https://www.nasdaq.com/market-activity/stocks/{sym.lower()}"}
        else:
            continue
        if type(q["price"]) not in (int, float) or not math.isfinite(q["price"]) or q["price"] <= 0:
            continue
        # Legacy history dates are unverified; no provider RVOL from that history.
        quotes[sym] = q
    day = ny.date().isoformat()
    eligible = {r[0] for r in scan if r[1] is not None or r[0] in listed_only}
    expected = len(eligible)
    missing.extend(sorted(eligible - quotes.keys()))
    threshold = max(3000, (expected * 8 + 9) // 10)
    current = sum(q.get("source_at_kind") == "bar_date" and q.get("source_at") == day for q in quotes.values())
    # In the regular session, a large yesterday-only payload must not replace a good release.
    ok = len(quotes) >= threshold and (sess != "regular" or current >= 3000)
    if not ok:
        errors.append("collect-failed: incomplete coverage or old daily bars")
    # Legacy dates remain immutable; add only aligned source-day observations.
    hd = verified_history_dates(hist) if hist is not None else []
    history_update = "no_history_source" if hist is None else "unchanged"
    if ok and hist is not None and sess in ("post","closed") and ny.weekday()<5 and ny.hour*60+ny.minute>=16*60+20 and (not hd or day>hd[-1]) and current>=3000:
        if append_verified_day(hist,day,quotes,min_rows=3000):
            with open("feed/market_hist.json","w") as f:
                json.dump(hist,f,separators=(",",":"),allow_nan=False)
            history_update = "appended_source_day"
        else:
            errors.append("hist coverage: insufficient aligned paired daily bars")
            history_update = "incomplete"
    idx_raw = batch_changes(list(INDICES.values()))
    indices = {k: {**idx_raw[s], "symbol": s} for k, s in INDICES.items() if s in idx_raw}
    etfs = batch_changes(ETFS)
    fx = usdils()
    finished = utcnow()
    feed = {
        "v": 2,
        "generated_at": finished, "started_at": ts,
        "elapsed_s": round(time.time() - t0, 1),
        "session": sess,
        "delay_note": "Delayed, not real-time. kind=current: today's Yahoo bar (~15 min delay + run interval); kind=close: last session close.",
        "n_quotes": len(quotes),
        "n_current": sum(1 for q in quotes.values() if q.get("kind") == "current"),
        "hist_days": len((hist or {}).get("dates", [])),
        "legacy_hist_unverified": bool(hist and hist.get("dates")),
        "verified_hist_days": len(verified_history_dates(hist)) if hist is not None else None,
        "history_update": history_update,
        "quotes": quotes,
        "indices": indices,
        "etfs": etfs,
        "usdils": fx,
        "missing": sorted(set(missing)),
        "errors": errors,
        "sources": ["Yahoo Finance batch (whole US market, current)", f"{market_scan.source} (universe)", "Yahoo Finance (indices, ETFs)",
                    "Bank of Israel PublicApi"],
    }
    n_yahoo = sum(1 for q in quotes.values() if q.get("source_at_kind") == "bar_date")
    diag = {"yahoo_quotes": n_yahoo, "nasdaq_fallback_quotes": len(quotes) - n_yahoo,
            "universe_source": market_scan.source, "universe_rows": len(scan), "eligible": expected, "min_coverage": threshold, "current_bar_count": current,
            "errors_by_source": {k: sum(1 for e in errors if e.startswith(k)) for k in ("yahoo", "boi", "nasdaq", "symbol", "hist")}}
    degraded = (not ok) or bool(errors) or bool(missing) or (sess == "regular" and feed["n_current"] == 0) or n_yahoo < 0.5 * max(len(quotes), 1)
    feed["received_at"] = finished
    feed["status"] = "collect-failed" if not ok else ("degraded" if degraded else "ok")
    feed["diagnostics"] = diag
    feed["release"] = {"id": finished + "-" + os.environ.get("GITHUB_RUN_ID", "local"),
                       "digest": hashlib.sha256(json.dumps(quotes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}
    run_url = (f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
               if os.environ.get("GITHUB_RUN_ID") else None)
    status = {"v": 1, "status": feed["status"], "collect_ok": ok, "publish_ok": True, "generated_at": finished, "n_quotes": len(quotes),
              "errors": errors, "diagnostics": diag, "run_url": run_url}
    with open("feed/status.json", "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, separators=(",", ":"))
    if not ok:
        # Never replace the last good latest.json with a truncated one: only status.json is published.
        print(json.dumps(status, ensure_ascii=False))
        raise SystemExit("market scan too small")
    with open("feed/latest.json", "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, separators=(",", ":"))
    print(json.dumps({k: feed[k] for k in ("generated_at", "elapsed_s", "session", "n_quotes", "n_current", "hist_days", "missing", "errors", "status")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
