"""CH-02: opt-in stdout-only provider for one public US stock.

No database, feed, credential, watchlist, schedule or publisher access.
"""
import argparse
import json
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from collections.abc import Mapping

if __package__:
    from .market_calendar import NY, CALENDAR, regular_close
else:
    from market_calendar import NY, CALENDAR, regular_close

# Same explicit Yahoo listing code/name contract as quotes_feed._source_listing.
LISTINGS = {("NMS", "NasdaqGS"): "XNAS", ("NGM", "NasdaqGM"): "XNAS",
            ("NCM", "NasdaqCM"): "XNAS", ("NYQ", "NYSE"): "XNYS",
            ("ASE", "NYSE American"): "XASE", ("PCX", "NYSEArca"): "ARCX"}
FIELDS = ("symbol", "currency", "exchangeTimezoneName", "instrumentType",
          "exchangeName", "fullExchangeName")
MAX_DAYS = 366
YF_VERSION = "1.8.0"


def ticker_id(symbol):
    # No alias rewriting: the requested DB ID must match provider identity.
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Z][A-Z0-9-]{0,11}", symbol):
        raise ValueError("unsupported exact ticker")
    return symbol


def clock_day(receipt):
    if not isinstance(receipt, datetime) or receipt.utcoffset() is None:
        raise ValueError("receipt must be timezone-aware")
    return receipt.astimezone(NY).date()


def days_between(start, end):
    if type(start) is not date or type(end) is not date or not 2 <= (end - start).days <= MAX_DAYS:
        raise ValueError("unsupported history range")
    while start < end:
        if regular_close(datetime.combine(start, time(), NY)) is not None:
            yield start
        start += timedelta(days=1)


def identity(symbol, metadata):
    if not isinstance(metadata, Mapping) or any(type(metadata.get(k)) is not str for k in FIELDS):
        raise ValueError("missing same-response listing identity")
    if (metadata["symbol"], metadata["currency"], metadata["exchangeTimezoneName"],
            metadata["instrumentType"]) != (symbol, "USD", "America/New_York", "EQUITY"):
        raise ValueError("mismatched source identity")
    mic = LISTINGS.get((metadata["exchangeName"], metadata["fullExchangeName"]))
    if mic is None:
        raise ValueError("unsupported operating listing")
    return mic


def numeric(value):
    if isinstance(value, (bool, str, bytes)) or value is None:
        raise ValueError("missing/non-numeric observation")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError("nonfinite observation")
    return f


def build(symbol, start, request_day, receipt, bars, metadata):
    """Convert the exact bounded response to the existing schema-1 read model.

    Today's evolving daily row is never returned. A split in the requested
    interval (including today if supplied) rejects the set: the source's
    price/volume basis across a split has not been independently verified.
    """
    ticker_id(symbol)
    observed_day = clock_day(receipt)
    if observed_day != request_day:
        raise ValueError("collection crossed exchange date; retry")
    mic = identity(symbol, metadata)
    expected = set(days_between(start, request_day))
    today_open = regular_close(datetime.combine(request_day, time(), NY)) is not None
    if not 2 <= len(expected) <= 1500:
        raise ValueError("too few complete sessions")
    seen, rows = set(), []
    required = {"Open", "High", "Low", "Close", "Volume", "Stock Splits"}
    if not required.issubset(bars.columns) or len(bars) > len(expected) + 1:
        raise ValueError("invalid history schema or count")
    for stamp, row in bars.iterrows():
        if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
            raise ValueError("missing exchange time zone")
        local = stamp.astimezone(NY)
        day = local.date()
        if local.time() != time() or day in seen or not start <= day <= request_day:
            raise ValueError("invalid, duplicate or out-of-range bar date")
        seen.add(day)
        if numeric(row["Stock Splits"]) != 0:
            raise ValueError("split present: price/volume basis not verified")
        if day == request_day:
            if not today_open:
                raise ValueError("closed-day bar")
            continue
        if day not in expected:
            raise ValueError("unexpected trading date")
        o, h, l, c = (numeric(row[k]) for k in ("Open", "High", "Low", "Close"))
        v = numeric(row["Volume"])
        if not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0 or not v.is_integer():
            raise ValueError("invalid OHLCV")
        rows.append({"time": day.isoformat(), "bar_date": day.isoformat(), "open": o,
                     "high": h, "low": l, "close": c, "volume": int(v)})
    if {date.fromisoformat(r["time"]) for r in rows} != expected:
        raise ValueError("missing complete session")
    # On trading days the response must include today's row to prove actions
    # in that day's feed. If it is unavailable (e.g. premarket), refuse the
    # candidate instead of guessing volume adjustment.
    if today_open and request_day not in seen:
        raise ValueError("current corporate-action coverage not evidenced")
    rows.sort(key=lambda r: r["time"])
    return {"schema": 1, "ticker": symbol, "interval": "1d", "complete": True,
            "source": "Yahoo Finance (daily history, delayed)", "currency": "USD",
            "mic": mic, "adjustment": "split-adjusted",
            "updated_at": receipt.astimezone(timezone.utc).isoformat(),
            "source_url": "https://finance.yahoo.com/quote/" + symbol + "/history/",
            "source_identity": {"kind": "yahoo_chart_listing", **{k: metadata[k] for k in FIELDS}},
            "volume_basis": "provider-reported shares; no split event reported in requested window",
            "coverage_from": rows[0]["time"], "coverage_to": rows[-1]["time"],
            "live": False, "rows": rows}


def collect(symbol, start, clock=lambda: datetime.now(timezone.utc), yf_module=None):
    ticker_id(symbol)
    today = clock_day(clock())
    # Validate calendar before contacting source, including today's action coverage.
    if not list(days_between(start, today)):
        raise ValueError("no covered trading sessions")
    regular_close(datetime.combine(today, time(), NY))
    if yf_module is None:
        import yfinance as yf_module
    if getattr(yf_module, "__version__", None) != YF_VERSION:
        raise ValueError("untested yfinance metadata cache version")
    ticker = yf_module.Ticker(symbol)
    raw = ticker.history(start=start.isoformat(), end=(today + timedelta(days=1)).isoformat(),
                         interval="1d", prepost=False, actions=True, auto_adjust=False,
                         back_adjust=False, repair=False, rounding=False, keepna=True,
                         timeout=10, raise_errors=True)
    receipt = clock()
    # Only cached metadata from this very history request, never a second
    # lazy metadata request whose issuer or timestamp can differ.
    metadata = getattr(getattr(ticker, "_price_history", None), "_history_metadata", None)
    return build(symbol, start, today, receipt, raw, metadata)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ticker")
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    print(json.dumps(collect(args.ticker, args.start), allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
