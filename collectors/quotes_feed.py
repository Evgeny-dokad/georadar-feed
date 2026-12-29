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
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Mapping
import logging
from collections import Counter
import math
from numbers import Real
import json
import os
import time
from datetime import date, datetime, timedelta, timezone

import requests
import yfinance as yf

import market_scan
from market_calendar import NY, session as market_session, regular_close
from publish_feed import history_dates
from fx_contract import boi_record, fx_digest, check_boi
from observed_scan import packet as scan_packet, bind as bind_scan

INDICES = {
    "Nasdaq": "^IXIC", "S&P 500": "^GSPC",
    "Dow Jones Industrial Average": "^DJI", "Russell 2000": "^RUT",
    "VIX": "^VIX", "US10Y": "^TNX",
    "DXY": "DX-Y.NYB", "Gold": "GC=F", "Brent": "BZ=F", "SOX": "^SOX",
}
ETFS = ["QTUM", "UFO", "ITA", "SOXX", "IGV", "CIBR", "BOTZ", "URA", "REMX",
        "XLK", "XLE", "XLF", "XLI", "XLV", "XLY", "XLU", "XLRE", "XBI",
        "IWM", "EIS", "EWT", "FXI", "GDX"]

# Only US equity cash indices share the existing cash-session calendar.
# VIX, yield proxies, currency index and commodity futures are not assumed
# to have this calendar or comparable daily sessions.
CASH_INDEX_SYMBOLS = frozenset(("^IXIC", "^GSPC", "^DJI", "^RUT", "^SOX"))
NONCASH_INDEX_SYMBOLS = frozenset(INDICES.values()) - CASH_INDEX_SYMBOLS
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


def index_session_return(closes, sessions):
    """Use only exact, consecutive US cash-index trading sessions.

    A missing trading day is not a weekend/holiday. The provider has a short
    window; an unknown calendar or nonconsecutive observation yields no return.
    """
    if len(closes) < sessions + 1:
        return None
    days = [x.date() for x in closes.index[-sessions-1:]]
    try:
        for earlier, later in zip(days, days[1:]):
            if later <= earlier or regular_close(datetime(later.year, later.month, later.day, tzinfo=NY)) is None:
                return None
            prev = later - timedelta(days=1)
            while prev > earlier and regular_close(datetime(prev.year, prev.month, prev.day, tzinfo=NY)) is None:
                prev -= timedelta(days=1)
            if prev != earlier or regular_close(datetime(earlier.year, earlier.month, earlier.day, tzinfo=NY)) is None:
                return None
        # Both endpoints and each intermediate bar must be valid observations.
        values = [float(closes.iloc[i]) for i in range(-sessions-1, 0)]
        if any(not math.isfinite(v) or v <= 0 for v in values):
            return None
        ret = (values[-1] / values[0] - 1) * 100
        return round(ret, 3) if math.isfinite(ret) else None
    except (ValueError, OverflowError, TypeError):
        return None


def etf_daily_row(closes, received_at):
    """Validate date-labelled bars for the existing US-listed ETF request.

    yfinance daily batches provide exchange-date labels, not trade timestamps.
    A current-day bar is an evolving aggregate even after the regular close;
    neither this function nor the return label certifies a final close.
    """
    received = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
    if received.utcoffset() is None:
        raise ValueError("missing ETF receipt timezone")
    ny = received.astimezone(NY)
    if not len(closes) or len(closes.index) != len(closes):
        raise ValueError("missing ETF daily observations")
    prior = None
    for stamp in closes.index:
        if not isinstance(stamp, datetime):
            raise ValueError("invalid ETF date label")
        # Daily download strips exchange time zones by default. If one is
        # retained, accept only a midnight label in the US session calendar.
        local = stamp if stamp.utcoffset() is None else stamp.astimezone(NY)
        day = local.date()
        if (local.hour or local.minute or local.second or local.microsecond
                or day != stamp.date() or day > ny.date()
                or (prior is not None and day <= prior)
                or regular_close(datetime(day.year, day.month, day.day, tzinfo=NY)) is None):
            raise ValueError("invalid ETF trading date sequence")
        prior = day
    raw_last = closes.iloc[-1]
    if not isinstance(raw_last, Real) or isinstance(raw_last, bool):
        raise ValueError("invalid ETF numeric type")
    last = float(raw_last)
    if not math.isfinite(last) or round(last, 4) <= 0:
        raise ValueError("invalid ETF price")
    today = prior == ny.date()
    if today and ny.hour * 60 + ny.minute < 570:
        raise ValueError("current ETF daily aggregate before regular open")
    # Historical gaps/invalid intermediate bars independently suppress a
    # horizon; no row-count shortcut, even for the five-session horizon.
    def change(sessions):
        if len(closes) < sessions + 1:
            return None
        values = [closes.iloc[i] for i in range(-sessions-1, 0)]
        if any(not isinstance(v, Real) or isinstance(v, bool) for v in values):
            return None
        return index_session_return(closes, sessions)

    row = {"v": round(last, 4), "received_at": received_at,
           "source_at": prior.isoformat(), "source_at_kind": "bar_date",
           "bar_date": prior.isoformat(), "date": prior.isoformat(),
           "bar_state": "current_day_daily_aggregate" if today else "prior_session_daily_bar",
           "return_basis": "delayed_current_daily_aggregate_vs_prior_daily_bar" if today else "delayed_prior_session_daily_bars",
           "chg": change(1)}
    change5 = change(5)
    if change5 is not None:
        row["chg5"] = change5
    return row


def batch_changes(symbols):
    """Daily-bar references in one batch; cash-index and ETF horizons require their exact sessions."""
    out = {}
    try:
        df = yf.download(symbols, period="10d", interval="1d", progress=False,
                         auto_adjust=False, group_by="ticker", threads=True)
    except Exception as e:  # noqa: BLE001
        errors.append(f"yahoo batch: {type(e).__name__}")
        missing.extend(s for s in symbols if s in CASH_INDEX_SYMBOLS or s in NONCASH_INDEX_SYMBOLS or s in ETFS)
        return out
    for s in symbols:
        try:
            c = df[s]["Close"].dropna()
            if s in ETFS:
                row = etf_daily_row(c, utcnow())
                row.update(src="Yahoo Finance (daily bars, delayed)",
                           url=f"https://finance.yahoo.com/quote/{s}")
                if row["chg"] is None or "chg5" not in row:
                    errors.append("yahoo etf: daily change unavailable for incomplete sessions")
                out[s] = row
                continue
            exact_index = s in CASH_INDEX_SYMBOLS
            reported_index = s in NONCASH_INDEX_SYMBOLS
            if len(c) < (1 if exact_index or reported_index else 2):
                missing.append(s)
                continue
            received_at = utcnow()
            if reported_index:
                # These existing provider instruments do not share a proven
                # cash-equity session calendar. Preserve their own daily date
                # label and receipt, not a market timestamp or 1d/5d return.
                receipt = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
                if receipt.utcoffset() is None:
                    raise ValueError("missing reported index receipt timezone")
                receipt_day = receipt.astimezone(timezone.utc).date()
                prior = None
                for stamp in c.index:
                    if not isinstance(stamp, datetime) or stamp.hour or stamp.minute or stamp.second or stamp.microsecond:
                        raise ValueError("invalid provider daily label")
                    day = stamp.date()  # no conversion to the US cash calendar
                    if day > receipt_day or prior is not None and day <= prior:
                        raise ValueError("invalid provider date sequence")
                    prior = day
                last = c.iloc[-1]
                if not isinstance(last, Real) or isinstance(last, bool) or not math.isfinite(last) or round(float(last), 4) <= 0:
                    raise ValueError("invalid reported index value")
                label = prior.isoformat()
                out[s] = {"v": round(float(last), 4), "received_at": received_at,
                          "source_at": label, "source_at_kind": "bar_date", "bar_date": label, "date": label,
                          "src": "Yahoo Finance (daily bars, reported; session unverified, not real-time)",
                          "url": f"https://finance.yahoo.com/quote/{s}", "chg": None,
                          "bar_state": "provider_daily_bar_unverified_session",
                          "return_basis": "unavailable_unverified_session_calendar"}
                continue
            if exact_index:
                # Daily labels, not actual market timestamps. Require the
                # existing cash calendar and the actual receipt's ET day.
                receipt = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
                if receipt.utcoffset() is None:
                    raise ValueError("missing index receipt timezone")
                received_ny = receipt.astimezone(NY)
                prior = None
                for stamp in c.index:
                    if not isinstance(stamp, datetime):
                        raise ValueError("invalid index date label")
                    local = stamp if stamp.utcoffset() is None else stamp.astimezone(NY)
                    day = local.date()
                    if (local.hour or local.minute or local.second or local.microsecond
                            or day != stamp.date() or day > received_ny.date()
                            or (prior is not None and day <= prior)
                            or regular_close(datetime(day.year, day.month, day.day, tzinfo=NY)) is None):
                        raise ValueError("invalid index trading date sequence")
                    prior = day
                last_raw = c.iloc[-1]
                if not isinstance(last_raw, Real) or isinstance(last_raw, bool) or not math.isfinite(last_raw) or round(float(last_raw), 4) <= 0:
                    raise ValueError("invalid index price")
                current_day = prior == received_ny.date()
                if current_day and received_ny.hour * 60 + received_ny.minute < 570:
                    raise ValueError("current cash index aggregate before regular open")

                def exact_change(sessions):
                    if len(c) < sessions + 1:
                        return None
                    values = [c.iloc[i] for i in range(-sessions-1, 0)]
                    if any(not isinstance(v, Real) or isinstance(v, bool) for v in values):
                        return None
                    return index_session_return(c, sessions)
            last = float(c.iloc[-1])
            row = {"v": round(last, 4),
                   "received_at": received_at, "source_at": str(c.index[-1].date()), "source_at_kind": "bar_date",
                   "chg": exact_change(1) if exact_index else round((last / float(c.iloc[-2]) - 1) * 100, 3),
                   "date": str(c.index[-1].date())}
            if exact_index:
                row["bar_state"] = "current_day_daily_aggregate" if current_day else "prior_session_daily_bar"
                row["return_basis"] = ("delayed_current_daily_aggregate_vs_prior_daily_bar"
                                       if current_day else "delayed_prior_session_daily_bars")
            if len(c) >= 6:
                change5 = exact_change(5) if exact_index else round((last / float(c.iloc[-6]) - 1) * 100, 3)
                if change5 is not None:
                    row["chg5"] = change5
            if exact_index and (row["chg"] is None or "chg5" not in row):
                errors.append("yahoo index: daily change unavailable for incomplete sessions")
            out[s] = row
        except Exception:  # noqa: BLE001
            missing.append(s)
    return out


def index_changes(ny):
    """Existing daily batch: cash-session passports or unverified references."""
    raw = batch_changes(list(INDICES.values()))
    indices = {}
    for name, symbol in INDICES.items():
        if symbol not in raw:
            continue
        row = raw[symbol]
        # Only exact US equity cash indices get a cash-session passport.
        # An ETF or a receipt time cannot substitute for that index.
        if symbol in CASH_INDEX_SYMBOLS:
            try:
                day = date.fromisoformat(row["source_at"])
                if (row.get("source_at_kind") != "bar_date" or row.get("date") != day.isoformat()
                    or row["source_at"] != day.isoformat() or day > ny.date()
                    or regular_close(datetime.combine(day, ny.time(), tzinfo=ny.tzinfo)) is None
                    or not math.isfinite(row["v"]) or row["v"] <= 0
                    or (row["chg"] is not None and not math.isfinite(row["chg"])) or ("chg5" in row and not math.isfinite(row["chg5"]))):
                    raise ValueError("invalid index daily bar")
            except (KeyError, ValueError, TypeError, OverflowError):
                missing.append(symbol)
                continue
            row = {**row, "bar_date": day.isoformat(), "src": "Yahoo Finance (daily bars, delayed)",
                   "url": f"https://finance.yahoo.com/quote/{symbol}"}
        indices[name] = {**row, "symbol": symbol}
    return indices


def usdils():
    fx = {}
    try:
        r = requests.get("https://boi.org.il/PublicApi/GetExchangeRates", timeout=15)
        r.raise_for_status()
        rows = [x for x in r.json().get("exchangeRates", []) if isinstance(x, dict) and x.get("key") == "USD"]
        if len(rows) != 1:
            raise ValueError("missing or conflicting BoI USD rate")
        fx["boi"] = boi_record(rows[0], utcnow())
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


def yahoo_prior_session(bar_day):
    """Previous known US cash trading day, never inferred from receipt time."""
    for offset in range(1, 13):
        prior = date.fromordinal(bar_day.toordinal() - offset)
        # Noon UTC is within the US pre-market/regular calendar window for
        # both standard and daylight time; it is not an observation timestamp.
        sess, _ = market_session(datetime(prior.year, prior.month, prior.day, 12, tzinfo=timezone.utc))
        if sess != "closed":
            return prior
    return None


# The collector is pinned to yfinance==1.8.0. Its download implementation
# calls Ticker.history once per ticker in a CPU-bounded pool, then discards
# the Ticker. PriceHistory caches the same chart response's metadata before
# parsing its OHLCV. Keeping that object gives us identity without a new
# request. Never call info, history_metadata or tradingPeriods here.
_YF_METADATA_FIELDS = ("symbol", "currency", "exchangeName", "fullExchangeName",
                       "exchangeTimezoneName", "instrumentType")
_YF_VERSION = "1.8.0"
# Map explicit Yahoo chart code AND name to an *operating listing MIC*.
# ISO 10383 / Nasdaq Trader NFNDS (not an individual trade execution venue).
_YF_LISTINGS = {
    ("NMS", "NasdaqGS"): ("XNAS", "NASDAQ"),
    ("NGM", "NasdaqGM"): ("XNAS", "NASDAQ"),
    ("NCM", "NasdaqCM"): ("XNAS", "NASDAQ"),
    ("NYQ", "NYSE"): ("XNYS", "NYSE"),
    ("ASE", "NYSE American"): ("XASE", "AMEX"),
    ("PCX", "NYSEArca"): ("ARCX", "NYSE ARCA"),
}
_UNIVERSE_LISTINGS = {"nasdaq": "XNAS", "nyse": "XNYS", "amex": "XASE", "arca": "ARCX",
                     "bats": "BATS", "iex": "IEXG"}


def _stock_chunk_session():
    # Same session initialization as yfinance.multi._download_impl (1.8.0).
    from yfinance._http import new_session
    from yfinance.data import YfData
    YfData(session=new_session())


def _stock_history_one(symbol):
    try:
        ticker = yf.Ticker(symbol)
        bars = ticker.history(period="5d", interval="1d", start=None, end=None, prepost=False,
                              actions=False, auto_adjust=False, back_adjust=False, repair=False,
                              rounding=False, keepna=False, timeout=10, raise_errors=True)
    except Exception:  # noqa: BLE001
        return None, None
    # Read cached, already-loaded metadata only. Accessing the public lazy
    # property without this cache can fetch a new history response.
    try:
        cached = getattr(getattr(ticker, "_price_history", None), "_history_metadata", None)
        metadata = {k: cached[k] for k in _YF_METADATA_FIELDS if k in cached} if isinstance(cached, dict) else None
    except Exception:  # noqa: BLE001
        metadata = None
    return bars, metadata


def _download_stock_chunk(part):
    if getattr(yf, "__version__", None) != _YF_VERSION:
        # Do not assume private metadata cache behavior in untested versions.
        # Retain the original prices-only path and do not attest identity.
        df = yf.download(part, period="5d", interval="1d", progress=False, group_by="ticker",
                         threads=True, auto_adjust=False)
        return {symbol: (df[symbol], None) for symbol in part if df is not None and symbol in df}
    if not part:
        return {}
    _stock_chunk_session()
    symbols = list(dict.fromkeys(s.upper() for s in part))
    workers = min(len(symbols), os.cpu_count() or 1)
    if logging.getLogger("yfinance").isEnabledFor(logging.DEBUG):
        workers = 1
    with ThreadPoolExecutor(max_workers=workers) as executor:
        rows = dict(zip(symbols, executor.map(_stock_history_one, symbols)))
    return {symbol: rows.get(symbol.upper(), (None, None)) for symbol in part}


def _source_listing(symbol, metadata):
    """Only supported USD equities explicitly identified in this price series."""
    if not isinstance(metadata, Mapping) or any(type(metadata.get(k)) is not str for k in _YF_METADATA_FIELDS):
        return None
    if (metadata["symbol"] != symbol or metadata["currency"] != "USD" or
            metadata["exchangeTimezoneName"] != "America/New_York" or metadata["instrumentType"] != "EQUITY"):
        return None
    return _YF_LISTINGS.get((metadata["exchangeName"], metadata["fullExchangeName"]))


def yahoo_batch(symbols, chunk=400):
    """Last daily bar for every symbol (today's bar is live-updating, delayed) in chunks."""
    out = {}
    ysym = {s: s.replace("/", "-").replace("^", "-P") for s in symbols}
    rev = {v: k for k, v in ysym.items()}
    aliases = Counter(ysym.values())
    ys = list(rev)
    for i in range(0, len(ys), chunk):
        part = ys[i:i + chunk]
        df = None
        for attempt in range(2):  # bounded retry with backoff; failures stay visible in "errors"
            try:
                df = _download_stock_chunk(part)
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
                bars, metadata = df.get(y, (None, None))
                if bars is None:
                    continue
                # A reported different symbol is a wrong-series risk; don't
                # publish that price as the requested symbol.
                if isinstance(metadata, Mapping) and metadata.get("symbol") is not None and metadata["symbol"] != y:
                    continue
                d = bars[["Close", "Volume"]].dropna()
                if len(d) < 1:
                    continue
                last = float(d["Close"].iloc[-1])
                day = d.index[-1].date()
                if not math.isfinite(last) or last <= 0:
                    continue
                prev = prev_day = change = pct = None
                if len(d) >= 2 and aliases[y] == 1:
                    try:
                        prior = d.index[-2].date()
                        previous_value = float(d["Close"].iloc[-2])
                        _, day_ny = market_session(datetime(day.year, day.month, day.day, 12, tzinfo=timezone.utc))
                        if (regular_close(day_ny) is not None and prior == yahoo_prior_session(day)
                            and math.isfinite(previous_value) and round(previous_value, 4) > 0):
                            raw_change, raw_pct = last - previous_value, (last / previous_value - 1) * 100
                            if math.isfinite(raw_change) and math.isfinite(raw_pct):
                                prev, prev_day = round(previous_value, 4), prior.isoformat()
                                change, pct = round(raw_change, 4), round(raw_pct, 3)
                    except (ValueError, TypeError, OverflowError):
                        pass
                out[rev[y]] = {"price": round(last, 4), "prev_close": prev,
                               "prev_close_date": prev_day, "chg": change, "chg_pct": pct,
                               "volume": float(d["Volume"].iloc[-1]), "date": day.isoformat(), "received_at": receipt}
                if aliases[y] == 1 and rev[y] == y and _source_listing(y, metadata):
                    out[rev[y]]["source_identity"] = {k: metadata[k] for k in _YF_METADATA_FIELDS}
            except Exception:  # noqa: BLE001
                pass
    return out


def session_ny():
    return market_session(NOW)

def load_hist():
    repo = os.environ.get("GITHUB_REPOSITORY", "Evgeny-dokad/georadar-feed")
    try:
        r = requests.get(f"https://raw.githubusercontent.com/{repo}/feed/market_hist.json", timeout=30)
        if r.status_code == 200:
            h = r.json()
            history_dates(h)
            return h
        errors.append(f"hist load: HTTP {r.status_code}")
    except Exception as e:  # noqa: BLE001
        errors.append(f"hist load: {type(e).__name__}")
    return None  # Do not replace a previously published history after unavailable input.


def main(observed_scan_proof=False, *, auxiliary_proof=False):
    t0 = time.time()
    os.makedirs("feed", exist_ok=True)
    sess, ny = session_ny()
    today_close = regular_close(ny)
    scan = market_scan.scan()
    scan_received_at = utcnow()
    errors.extend(market_scan.notes)
    listed_only = {r[0] for r in scan if market_scan.is_directory_row(r)}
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
        # Also reject an unsolicited Yahoo row for a noneligible primary candidate.
        if price is None and sym not in listed_only:
            continue
        y = yq.get(sym)
        if y:
            try:
                if date.fromisoformat(y["date"]) > ny.date() or (y["date"] == ny.date().isoformat() and today_close is None):
                    errors.append("yahoo source date: future or closed-day bar")
                    continue
            except (ValueError, TypeError):
                errors.append("yahoo source date: malformed bar")
                continue
            q = {"t": sym, "price": y["price"], "chg": y["chg"], "chg_pct": y["chg_pct"], "volume": y["volume"],
                 "prev_close": y["prev_close"], "prev_close_date": y.get("prev_close_date"),
                 "mcap": mcap, "bar_date": y["date"], "ts": ts,
                 "received_at": y["received_at"], "source_at": y["date"], "source_at_kind": "bar_date",
                 "kind": "current" if y["date"] == ny.date().isoformat() else "close",
                 "session": sess, "src": "Yahoo Finance (batch, delayed)",
                 "url": f"https://finance.yahoo.com/quote/{sym}"}
            # The existing universe's market is only corroboration. It must
            # not manufacture an identity in the absence of chart metadata.
            metadata = y.get("source_identity")
            listing = _source_listing(sym, metadata)
            if listing:
                mic, exchange = listing
                expected_mic = _UNIVERSE_LISTINGS.get(str(exch).lower())
                if expected_mic and expected_mic != mic:
                    errors.append("yahoo source identity: conflicting listing")
                else:
                    q.update(currency="USD", mic=mic, exchange=exchange,
                             source_identity={"kind": "yahoo_chart_listing", **{k: metadata[k] for k in _YF_METADATA_FIELDS}},
                             identity={"ticker": sym, "currency": "USD", "mic": mic,
                                       "src": q["src"], "url": q["url"], "as_of": q["bar_date"], "verified": True})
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
    # Preserve legacy history byte-for-byte. Publishing latest/status without a history file
    # leaves the prior leased history untouched until source-date alignment can be verified.
    indices = index_changes(ny)
    etfs = batch_changes(ETFS)
    fx = usdils()
    finished = utcnow()
    # FX enrichment never blocks otherwise valid equity collection. Do not bind
    # a malformed optional object, and do not report it as an admitted official rate.
    had_fx = bool(fx)
    for key in list(fx):
        try:
            if key not in ("boi", "market") or not isinstance(fx[key], dict):
                raise ValueError("unknown FX object")
            fx_digest(fx[key])  # finite JSON only
            if key == "boi":
                check_boi(fx[key], finished)
        except (TypeError, ValueError, OverflowError):
            errors.append(f"{'boi' if key == 'boi' else 'yahoo'} FX: invalid optional record")
            del fx[key]
    if had_fx and not fx:
        missing.append("USDILS")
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
        "verified_hist_days": None,
        "history_update": "paused_legacy_unverified",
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
    if ok:
        # Stock digest is unchanged; optional FX content has its own digest
        # and exact matching successful status. Failed status authenticates no FX.
        feed["release"]["fx_digest"] = fx_digest(fx)
        status["fx_digest"] = feed["release"]["fx_digest"]
        if auxiliary_proof is True:
            # Explicit local/test opt-in only; CLI/workflow remains legacy.
            from auxiliary_integrity import auxiliary_digest
            feed["release"]["aux_digest"] = auxiliary_digest(feed)
            status["aux_digest"] = feed["release"]["aux_digest"]
        if observed_scan_proof is True:
            if market_scan.coverage.get("unique_admitted") != len(scan):
                raise ValueError("scan coverage disagrees with admitted rows")
            bind_scan(feed, status, scan_packet(feed, market_scan.coverage, expected))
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
