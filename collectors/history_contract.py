"""Disabled CH-02 daily history adapter for the existing price_history schema.

Pure validation/planning only. Consumes exactly the already downloaded daily
frame and cached metadata from PR12 _stock_history_one; never requests data,
writes a file or database, or enables an integration. Adjustment basis and
temporal DATA-09 identity require independently verified input evidence.
"""
from datetime import date, datetime, timedelta, timezone
import math
import re
from collections.abc import Mapping
try:
    from .market_calendar import NY, regular_close
except ImportError:
    from market_calendar import NY, regular_close

VERSION = "1.8.0"
OPTIONS = dict(period="5d", interval="1d", start=None, end=None, prepost=False,
               actions=False, auto_adjust=False, back_adjust=False, repair=False,
               rounding=False, keepna=False, timeout=10, raise_errors=True)
LISTINGS = {
    ("NMS", "NasdaqGS"): "XNAS", ("NGM", "NasdaqGM"): "XNAS",
    ("NCM", "NasdaqCM"): "XNAS", ("NYQ", "NYSE"): "XNYS",
    ("ASE", "NYSE American"): "XASE", ("PCX", "NYSEArca"): "ARCX",
}
META = ("symbol", "currency", "exchangeName", "fullExchangeName",
        "exchangeTimezoneName", "instrumentType")
COLUMNS = ("Open", "High", "Low", "Close", "Volume")
MAX_ROWS = 1500
SOURCE = "Yahoo Finance (daily bars, delayed)"


class HistoryRejected(ValueError):
    """No partial output on invalid provenance or data."""


def need(value, reason):
    if not value:
        raise HistoryRejected(reason)


def day(value):
    need(type(value) is str and re.fullmatch(r"\d{4}-\d\d-\d\d", value), "invalid_date")
    try:
        return date.fromisoformat(value)
    except ValueError as e:
        raise HistoryRejected("invalid_date") from e


def clock(value):
    need(type(value) is str and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value),
         "invalid_clock")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError as e:
        raise HistoryRejected("invalid_clock") from e


def cash_day(d):
    try:
        return regular_close(datetime(d.year, d.month, d.day, 12, tzinfo=NY)) is not None
    except ValueError as e:
        raise HistoryRejected("calendar_unverified") from e


def previous_day(d):
    for n in range(1, 13):
        p = d - timedelta(days=n)
        if cash_day(p):
            return p
    raise HistoryRejected("calendar_unverified")


def ticker(value):
    need(type(value) is str and re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,23}", value), "identity")
    return value


def instrument_id(value):
    need(type(value) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,31}:[A-Za-z0-9][A-Za-z0-9_.-]{1,95}", value)
         and not re.match(r"(?i)^(ticker|symbol|cik):", value), "identity")
    return value


def meta_listing(symbol, metadata):
    need(isinstance(metadata, Mapping) and all(type(metadata.get(k)) is str for k in META), "chart_metadata")
    need(metadata["symbol"] == symbol and metadata["currency"] == "USD" and
         metadata["exchangeTimezoneName"] == "America/New_York" and metadata["instrumentType"] == "EQUITY",
         "chart_identity")
    mic = LISTINGS.get((metadata["exchangeName"], metadata["fullExchangeName"]))
    need(mic is not None, "chart_identity")
    return mic


def _registry_alias(x):
    # Only explicit verified aliases; interval valid_to is exclusive, as in DATA-09.
    if not isinstance(x, Mapping) or x.get("verified") is not True:
        return None
    i = instrument_id(x.get("instrument_id"))
    t = ticker(x.get("ticker"))
    m = x.get("exchange")
    need(type(m) is str and re.fullmatch(r"[A-Z0-9]{4}", m), "registry_invalid")
    f = day(x.get("valid_from"))
    end = None if x.get("valid_to") is None else day(x["valid_to"])
    need(end is None or f < end, "registry_invalid")
    k, cik, src = x.get("type"), x.get("cik"), x.get("source")
    need(type(k) is str and re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", k), "registry_invalid")
    need(cik is None or (type(cik) is str and re.fullmatch(r"\d{1,10}", cik) and int(cik) > 0),
         "registry_invalid")
    need(type(src) is str and bool(src.strip()) and len(src) <= 500, "registry_invalid")
    need(x.get("currency", "USD") == "USD", "registry_currency")
    return i, t, m, f, end, k, cik.zfill(10) if cik else None


def _resolve(symbol, mic, dates, registry):
    need(isinstance(registry, (tuple, list)) and 0 < len(registry) <= 20000, "registry_required")
    aliases = [a for a in map(_registry_alias, registry) if a is not None]
    observed = set()
    for d in dates:
        active = [a for a in aliases if a[3] <= d and (a[4] is None or d < a[4])]
        matches = [a for a in active if a[1] == symbol and a[2] == mic]
        shapes = {(a[0], a[1], a[2], a[5], a[6]) for a in matches}
        need(len(shapes) == 1, "registry_missing_or_ambiguous")
        hit = next(iter(shapes))
        need(not any(a[0] == hit[0] and a[2] == mic and (a[1], a[5], a[6]) != (symbol, hit[3], hit[4])
                     for a in active), "registry_ambiguous")
        observed.add(hit)
    need(len(observed) == 1, "registry_discontinuity")
    return next(iter(observed))[0]


def _basis(evidence, symbol, mic, first, last, receipt):
    # The retrieval options alone are NOT proof of provider normalization.
    # The operator must supply separately verified, dated basis evidence.
    need(isinstance(evidence, Mapping) and evidence.get("verified") is True and
         evidence.get("provider") == "Yahoo Finance" and evidence.get("library_version") == VERSION and
         evidence.get("ticker") == symbol and evidence.get("mic") == mic and
         evidence.get("adjustment") in ("raw", "split-adjusted"), "adjustment_unverified")
    source = evidence.get("source")
    need(type(source) is str and bool(source.strip()) and len(source) <= 500, "adjustment_unverified")
    need(day(evidence.get("valid_from")) <= first <= last <= day(evidence.get("valid_through")) and
         clock(evidence.get("verified_at")) <= receipt, "adjustment_unverified")
    return evidence["adjustment"]


def _finite(value):
    # Numpy reals from the pinned frame can safely convert; no string/boolean coercion.
    if isinstance(value, (str, bytes, bool)) or type(value).__name__ == "bool_":
        raise HistoryRejected("bar_value")
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError) as e:
        raise HistoryRejected("bar_value") from e
    need(math.isfinite(v), "bar_value")
    return v


def _ohlcv(row):
    o, h, l, c, v = [_finite(row[k]) for k in ("Open", "High", "Low", "Close", "Volume")]
    need(min(o, h, l, c) > 0 and l <= min(o, c) and h >= max(o, c) and l <= h and v >= 0,
         "bar_geometry")
    return {"open": o, "high": h, "low": l, "close": c, "volume": v}


def _contiguous(dates):
    need(len(dates) >= 2 and len(dates) <= MAX_ROWS, "range_size")
    need(all(cash_day(d) for d in dates), "closed_day_bar")
    need(all(previous_day(b) == a for a, b in zip(dates, dates[1:])), "missing_or_duplicate_session")


def build_history(symbol, bars, metadata, *, library_version, history_options,
                  received_at, registry, adjustment_evidence, now):
    """Return a read-only schema1 document for an independently attested range.

    The request's current NY date is deliberately excluded, even after close:
    cached chart metadata does not prove same-day finality. Prior day range
    must reach the immediately previous cash trading date. No data is emitted
    when the frame/registry/adjustment proof is absent or inconsistent.
    """
    symbol = ticker(symbol)
    receipt = clock(received_at)
    need(receipt <= clock(now), "future_receipt")
    need(library_version == VERSION and type(history_options) is dict and
         history_options.keys() == OPTIONS.keys() and
         all(type(history_options[k]) is type(v) and history_options[k] == v for k, v in OPTIONS.items()),
         "request_unverified")
    mic = meta_listing(symbol, metadata)
    today = receipt.astimezone(NY).date()
    # The existing request is period=5d, which cannot prove a longer range.
    try:
        columns = list(bars.columns)
        dates = list(bars.index)
        need(2 <= len(dates) <= 5 and len(set(columns)) == len(columns) and
             set(COLUMNS) <= set(columns) and set(columns) <= set(COLUMNS) | {"Adj Close"},
             "frame_shape")
        need(str(bars.index.tz) == "America/New_York", "frame_timezone")
    except (AttributeError, TypeError) as e:
        raise HistoryRejected("frame_shape") from e
    rows, accepted = [], []
    prior = None
    for pos, raw in enumerate(dates):
        need(isinstance(raw, datetime) and str(raw.tzinfo) == "America/New_York" and
             raw.hour == raw.minute == raw.second == raw.microsecond == 0, "bar_date_label")
        d = raw.date()
        need(d <= today and cash_day(d), "future_or_closed_bar")
        need(prior is None or d > prior, "missing_or_duplicate_session")
        prior = d
        if d == today:
            continue  # never label an intraday/possibly unfinished daily bar complete
        try:
            numbers = _ohlcv(bars.iloc[pos])
        except (KeyError, IndexError, TypeError) as e:
            raise HistoryRejected("bar_missing_field") from e
        accepted.append(d)
        rows.append({"time": d.isoformat(), "bar_date": d.isoformat(), "ticker": symbol, "mic": mic, **numbers})
    _contiguous(accepted)
    need(accepted[-1] == previous_day(today), "latest_closed_session_absent")
    # Resolve continuity also at receipt's latest published chart identity date.
    identity = _resolve(symbol, mic, list(dict.fromkeys(accepted + [today])), registry)
    basis = _basis(adjustment_evidence, symbol, mic, accepted[0], accepted[-1], receipt)
    for row in rows:
        row["instrument_id"] = identity
    return {"schema": 1, "ticker": symbol, "interval": "1d", "complete": True,
            "adjustment": basis, "source": SOURCE, "currency": "USD", "mic": mic,
            "instrument_id": identity, "updated_at": received_at, "rows": rows,
            "coverage_from": accepted[0].isoformat(), "coverage_through": accepted[-1].isoformat(),
            "provenance": {"kind": "same_response_daily_chart", "library_version": VERSION,
                           "source_url": f"https://finance.yahoo.com/quote/{symbol}",
                           "basis_source": adjustment_evidence["source"],
                           "basis_verified_at": adjustment_evidence["verified_at"],
                           "basis_valid_from": adjustment_evidence["valid_from"],
                           "basis_valid_through": adjustment_evidence["valid_through"]}}


def _checked_doc(doc):
    need(isinstance(doc, dict) and doc.get("schema") == 1 and doc.get("interval") == "1d" and
         doc.get("complete") is True and doc.get("currency") == "USD" and doc.get("source") == SOURCE and
         doc.get("adjustment") in ("raw", "split-adjusted"), "document_contract")
    symbol = ticker(doc.get("ticker"))
    i = instrument_id(doc.get("instrument_id"))
    mic = doc.get("mic")
    need(mic in set(LISTINGS.values()), "document_contract")
    receipt = clock(doc.get("updated_at"))
    today = receipt.astimezone(NY).date()
    p = doc.get("provenance")
    need(isinstance(p, dict) and p.get("kind") == "same_response_daily_chart" and
         p.get("library_version") == VERSION and p.get("source_url") == f"https://finance.yahoo.com/quote/{symbol}" and
         type(p.get("basis_source")) is str and p["basis_source"].strip() and
         clock(p.get("basis_verified_at")) <= receipt, "document_provenance")
    need(type(doc.get("rows")) is list and 2 <= len(doc["rows"]) <= MAX_ROWS, "document_rows")
    dates = []
    for row in doc["rows"]:
        need(isinstance(row, dict) and row.get("ticker") == symbol and row.get("instrument_id") == i and
             row.get("mic") == mic and row.get("bar_date") == row.get("time"), "document_identity")
        d = day(row.get("time"))
        need(d < today, "future_or_closed_bar")
        try:
            _ohlcv({k.capitalize(): row[k] for k in ("open", "high", "low", "close", "volume")})
        except (KeyError, TypeError) as e:
            raise HistoryRejected("bar_missing_field") from e
        dates.append(d)
    _contiguous(dates)
    need(day(p.get("basis_valid_from")) <= dates[0] <= dates[-1] <= day(p.get("basis_valid_through")),
         "adjustment_unverified")
    need(doc.get("coverage_from") == dates[0].isoformat() and doc.get("coverage_through") == dates[-1].isoformat()
         and dates[-1] == previous_day(today), "document_coverage")
    return dates, receipt


def merge_history(previous, incoming, *, registry, now):
    """Pure append/idempotence plan. No mutation, no overwrite of observations.

    Only documents built by this exact contract are supported; arbitrary legacy
    price_history or market_hist require separately reviewed migration.
    """
    old_dates, old_receipt = _checked_doc(previous)
    new_dates, new_receipt = _checked_doc(incoming)
    need(old_receipt <= new_receipt <= clock(now), "receipt_regression")
    need(all(previous[k] == incoming[k] for k in ("ticker", "mic", "currency", "instrument_id", "adjustment")) and
         previous["provenance"]["basis_source"] == incoming["provenance"]["basis_source"], "basis_or_identity_changed")
    rows = dict(zip(old_dates, previous["rows"]))
    for d, row in zip(new_dates, incoming["rows"]):
        need(d not in rows or rows[d] == row, "conflicting_repeat")
        rows[d] = row
    dates = sorted(rows)
    _contiguous(dates)
    need(_resolve(incoming["ticker"], incoming["mic"], dates + [new_receipt.astimezone(NY).date()], registry)
         == incoming["instrument_id"], "registry_discontinuity")
    need(dates[-1] == new_dates[-1], "source_day_regression")
    if dates == old_dates:
        return previous  # exact repeat does not refresh old receipt
    need(new_receipt > old_receipt, "conflicting_same_receipt")
    out = {**incoming, "rows": [rows[d].copy() for d in dates], "coverage_from": dates[0].isoformat(),
           "coverage_through": dates[-1].isoformat()}
    _checked_doc(out)
    return out
