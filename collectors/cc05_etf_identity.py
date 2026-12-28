"""CC-05 opt-in offline ETF chart identity evidence for terminal PR271.

No provider calls, I/O, workflow, collector integration or mutation. The
existing batch discards metadata; never turn its symbol key into an ETF proof.
"""
import hashlib
import json
import math
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from market_calendar import NY, regular_close

_MAX_BYTES = 1024 * 1024
_MAX_ROWS = 23
# Aligned with existing quotes_feed._YF_LISTINGS and terminal PR271.
_LISTINGS = {
    ("NMS", "NasdaqGS"): "XNAS", ("NGM", "NasdaqGM"): "XNAS",
    ("NCM", "NasdaqCM"): "XNAS", ("NYQ", "NYSE"): "XNYS",
    ("ASE", "NYSE American"): "XASE", ("PCX", "NYSEArca"): "ARCX",
}
_SOURCE = "Yahoo Finance (daily bars, delayed)"


def _symbol(value):
    return type(value) is str and re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", value) is not None


def _instant(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value):
        raise ValueError("invalid-utc-clock")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj or key in ("__proto__", "constructor", "prototype"):
            raise ValueError("duplicate-or-dangerous-key")
        obj[key] = value
    return obj


def _constant(_):
    raise ValueError("nonfinite-json")


def _marks(value, depth=0):
    if depth > 32:
        raise ValueError("too-deep")
    if isinstance(value, dict):
        return (value.get("_demo") is True or value.get("_synthetic") is True
                or any(_marks(v, depth + 1) for v in value.values()))
    if isinstance(value, (list, tuple)):
        return any(_marks(v, depth + 1) for v in value)
    return False


def _chart_url(symbol, value):
    if type(value) is not str or len(value) > 2000 or any(ord(c) <= 32 for c in value):
        raise ValueError("chart-url")
    u = urlsplit(value)
    q = parse_qs(u.query, keep_blank_values=True, max_num_fields=30)
    if (u.scheme != "https" or u.netloc not in ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
            or u.path != "/v8/finance/chart/" + symbol or u.fragment
            or q.get("interval") != ["1d"] or "symbol" in q or "symbols" in q):
        raise ValueError("chart-url")


def _proof(symbol, row, supplied, now):
    """Require actual supplied chart bytes with exact day/price and ETF metadata.

    A current listing metadata response cannot establish historical listing
    continuity. Restrict to same ET day of row and independent chart receipt.
    """
    if not isinstance(row, dict) or _marks(row) or not isinstance(supplied, dict) or _marks(supplied):
        raise ValueError("row-or-evidence")
    if any(k in row for k in ("retained", "retained_reason", "retained_kind", "kind", "at", "ts",
                              "observed_at", "source_timestamp", "session", "identity", "source_identity",
                              "currency", "mic", "exchange", "symbol", "ticker", "t")):
        raise ValueError("row-conflict")
    day = row.get("source_at")
    recv_row = _instant(row.get("received_at"))
    recv = _instant(supplied.get("received_at"))
    row_ny = recv_row.astimezone(NY)
    proof_ny = recv.astimezone(NY)
    if (recv_row > recv or recv > now or day != row_ny.date().isoformat() or day != proof_ny.date().isoformat()
            or regular_close(row_ny) is None or row_ny.hour * 60 + row_ny.minute < 570):
        raise ValueError("historical-or-clock-unverified")
    url = "https://finance.yahoo.com/quote/" + symbol
    if (row.get("date") != day or row.get("bar_date") != day or row.get("source_at_kind") != "bar_date"
            or row.get("bar_state") != "current_day_daily_aggregate"
            or row.get("return_basis") != "delayed_current_daily_aggregate_vs_prior_daily_bar"
            or row.get("src") != _SOURCE or row.get("url") != url
            or not _number(row.get("v")) or row["v"] <= 0):
        raise ValueError("row-contract")
    if "chg" not in row or row["chg"] is not None and (not _number(row["chg"]) or row["chg"] <= -100):
        raise ValueError("row-return")
    if "chg5" in row and (row["chg"] is None or not _number(row["chg5"]) or row["chg5"] <= -100):
        raise ValueError("row-return")
    if supplied.get("symbol") != symbol:
        raise ValueError("symbol-mismatch")
    source_url = supplied.get("source_url")
    _chart_url(symbol, source_url)
    raw = supplied.get("raw_bytes")
    if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_BYTES:
        raise ValueError("raw-size")
    digest = hashlib.sha256(raw).hexdigest()
    if supplied.get("raw_sha256") != digest:
        raise ValueError("raw-digest")
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
    if _marks(doc):
        raise ValueError("demo-chart")
    chart = doc["chart"]
    results = chart["result"]
    if chart.get("error") is not None or not isinstance(results, list) or len(results) != 1:
        raise ValueError("chart-envelope")
    result = results[0]
    meta = result["meta"]
    if (meta.get("symbol") != symbol or meta.get("currency") != "USD"
            or meta.get("instrumentType") != "ETF" or meta.get("exchangeTimezoneName") != "America/New_York"
            or meta.get("dataGranularity") != "1d"):
        raise ValueError("listing-contract")
    mic = _LISTINGS.get((meta.get("exchangeName"), meta.get("fullExchangeName")))
    if mic is None:
        raise ValueError("listing-unknown")
    # Require a single date-labelled chart observation matching the admitted
    # batch's same-day daily aggregate. Do not interpret daily timestamp as trade.
    timestamps = result["timestamp"]
    quote = result["indicators"]["quote"]
    if not isinstance(quote, list) or len(quote) != 1:
        raise ValueError("chart-series")
    closes = quote[0]["close"]
    if (not isinstance(timestamps, list) or not isinstance(closes, list)
            or not 1 <= len(timestamps) <= 100 or len(closes) != len(timestamps)):
        raise ValueError("chart-series")
    prior = None
    matching = []
    for ts, value in zip(timestamps, closes):
        if type(ts) is not int or not 0 <= ts <= 4102444800:
            raise ValueError("chart-clock")
        instant = datetime.fromtimestamp(ts, timezone.utc)
        local = instant.astimezone(NY)
        d = local.date().isoformat()
        if instant > recv or prior is not None and d <= prior or regular_close(local) is None:
            raise ValueError("chart-clock")
        prior = d
        if d == day:
            matching.append(value)
    if (len(matching) != 1 or not _number(matching[0]) or matching[0] <= 0
            or round(matching[0], 4) != row["v"]):
        raise ValueError("chart-day-or-price-conflict")
    # Exact local caller-attested identity input expected by PR271. No source_at
    # timestamp, final-close, verified:true or signal semantics are fabricated.
    return {
        "symbol": symbol, "currency": "USD", "mic": mic, "instrumentType": "ETF",
        "exchangeName": meta["exchangeName"], "fullExchangeName": meta["fullExchangeName"],
        "exchangeTimezoneName": meta["exchangeTimezoneName"], "as_of": day,
        "received_at": supplied["received_at"], "url": url, "source_url": source_url,
        "raw_sha256": digest,
    }


def preview_identity_proofs(etf_rows, supplied, *, now):
    """No input mutation; bounded opt-in output separately handed to PR271.

    Supplied is a list of explicit receipts with symbol, source_url, raw_bytes,
    raw_sha256, received_at; any duplicated symbol is excluded, even if equal.
    Caller is responsible for verifying actual TLS acquisition and receipt
    context; a hash alone is not provenance or authorization.
    """
    result = {"identities": [], "rejected": {}, "write_authorized": False, "live": False}
    if (not isinstance(etf_rows, dict) or not isinstance(supplied, list)
            or len(etf_rows) > _MAX_ROWS or len(supplied) > _MAX_ROWS
            or not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None
            or any(not _symbol(t) for t in etf_rows)):
        result["code"] = "input-invalid"
        return result
    groups = {}
    for proof in supplied:
        if not isinstance(proof, dict) or not _symbol(proof.get("symbol")) or proof["symbol"] not in etf_rows:
            result["code"] = "unexpected-proof"
            return result
        groups.setdefault(proof["symbol"], []).append(proof)
    for symbol, row in etf_rows.items():
        records = groups.get(symbol, [])
        if len(records) != 1:
            result["rejected"][symbol] = "missing-proof" if not records else "duplicate-proof"
            continue
        try:
            result["identities"].append(_proof(symbol, row, records[0], now))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, RecursionError):
            result["rejected"][symbol] = "proof-unverified"
    return result
