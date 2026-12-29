"""SCR-01: disabled local projection of an observed public listing cohort.

No source collection, storage, scheduler or market denominator inference.
Caller must supply and independently verify the membership and history receipts.
"""
from datetime import date, datetime, time, timedelta
from collections.abc import Mapping
import math
import re

try:
    from .market_calendar import NY, regular_close
except ImportError:
    from market_calendar import NY, regular_close

TICKER = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,14}\Z")
SAMPLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,79}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
SCREEN = "https://api.nasdaq.com/api/screener/stocks"
NASDAQ = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
LISTINGS = {("NMS", "NasdaqGS"): "XNAS", ("NGM", "NasdaqGM"): "XNAS",
            ("NCM", "NasdaqCM"): "XNAS", ("NYQ", "NYSE"): "XNYS",
            ("ASE", "NYSE American"): "XASE", ("PCX", "NYSEArca"): "ARCX"}
HISTORY_SOURCE = "Yahoo Finance (daily history, delayed)"
VOLUME_BASIS = "provider-reported shares; no split event reported in requested window"
MAX_SAFE_INT = 2**53 - 1


def date_value(value):
    if not isinstance(value, str):
        raise ValueError("date required")
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid date") from None
    if value != d.isoformat():
        raise ValueError("noncanonical date")
    return d


def instant(value):
    if not isinstance(value, str):
        raise ValueError("receipt required")
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("invalid receipt") from None
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("missing receipt timezone")
    return stamp


def valid_ticker(value):
    return isinstance(value, str) and bool(TICKER.fullmatch(value))


def listing(meta, symbol, mic):
    if not isinstance(meta, Mapping):
        return False
    names = (meta.get("exchangeName"), meta.get("fullExchangeName"))
    return (all(isinstance(v, str) for v in names) and LISTINGS.get(names) == mic
            and meta.get("kind") == "yahoo_chart_listing" and meta.get("symbol") == symbol
            and meta.get("currency") == "USD" and meta.get("instrumentType") == "EQUITY"
            and meta.get("exchangeTimezoneName") == "America/New_York")


def source_ok(member, mic):
    origin, url = member.get("origin"), member.get("source_url")
    if origin == "screener":
        return url == SCREEN and mic in ("XNAS", "XNYS", "XASE")
    if origin == "directory":
        return ((url == NASDAQ and mic == "XNAS")
                or (url == OTHER and mic in ("XNYS", "XASE", "ARCX")))
    return False


def covered_sessions(first, last, limit):
    if first > last or (last-first).days > limit * 3:
        raise ValueError("invalid coverage bounds")
    out = []
    d = first
    while d <= last:
        if regular_close(datetime.combine(d,time(),NY)) is not None:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def numeric(value):
    try:
        return type(value) in (int,float) and math.isfinite(value) and value > 0 and (type(value) is not int or value<=MAX_SAFE_INT)
    except OverflowError:
        return False


def preview(snapshot, sessions, histories, now):
    """Return exact terminal schema-1 breadth preview and explicit diagnostics.

    The only admitted universe is a counted *observed sample*; source receipt
    hashes are supplied evidence, not independently recomputed or authenticated.
    Invalid/duplicate membership refuses the cohort instead of shrinking its
    denominator. Duplicate or invalid history omits that member's row only.
    """
    cutoff = instant(now).astimezone(NY)
    if not isinstance(sessions,list) or not 2 <= len(sessions) <= 200:
        raise ValueError("explicit session sequence required")
    days = [date_value(s) for s in sessions]
    if days[-1] >= cutoff.date() or sessions != covered_sessions(days[0], days[-1], 200):
        raise ValueError("missing, nonconsecutive or not prior closed sessions")
    if not isinstance(snapshot, Mapping) or snapshot.get("schema") != "georadar.public-membership-preview.v1":
        raise ValueError("membership schema")
    source_id = snapshot.get("universe")
    if not isinstance(source_id,str) or not SAMPLE_ID.fullmatch(source_id):
        raise ValueError("invalid universe id")
    observed = date_value(snapshot.get("membership_date"))
    receipt = instant(snapshot.get("received_at"))
    if receipt > cutoff or receipt.astimezone(NY).date()!=observed or observed > days[-1]:
        raise ValueError("membership receipt/date mismatch")
    # Membership itself may be observed on a holiday, but its calendar year
    # must be known and there can be no later observation masquerading as it.
    regular_close(datetime.combine(observed,time(),NY))
    members = snapshot.get("members")
    coverage = snapshot.get("coverage")
    if (not isinstance(members,list) or not 1 <= len(members) <= 15000
            or not isinstance(coverage,Mapping)
            or type(coverage.get("unique_admitted")) is not int
            or coverage["unique_admitted"] != len(members)
            or "market_denominator" not in coverage or coverage["market_denominator"] is not None
            or coverage.get("complete_market_verified") is not False):
        raise ValueError("observed sample count only; no proven full-market denominator")
    member_map = {}
    origins = set()
    for member in members:
        if not isinstance(member,Mapping):
            raise ValueError("invalid member")
        symbol,mic = member.get("ticker"),member.get("mic")
        digest=member.get("source_sha256")
        identity_receipt=instant(member.get("identity_received_at"))
        if (not valid_ticker(symbol) or symbol in member_map
                or not isinstance(mic,str) or not source_ok(member,mic)
                or not listing(member.get("source_identity"),symbol,mic)
                or identity_receipt > cutoff or identity_receipt.astimezone(NY).date()!=observed
                or not isinstance(digest,str) or not SHA256.fullmatch(digest)):
            raise ValueError("invalid, duplicate or conflicting membership")
        member_map[symbol]=mic
        origins.add(member["origin"])

    if not isinstance(histories,list) or len(histories)>30000:
        raise ValueError("history input bound")
    by, duplicate = {},set()
    ignored = 0
    total_rows = 0
    for history in histories:
        if not isinstance(history,Mapping) or not valid_ticker(history.get("ticker")) or history["ticker"] not in member_map:
            ignored += 1
            continue
        symbol=history["ticker"]
        rows=history.get("rows")
        if isinstance(rows,list):
            total_rows+=len(rows)
        if total_rows>3_000_000:
            raise ValueError("history rows exceed local bound")
        if symbol in by:
            duplicate.add(symbol)
        by[symbol]=history

    accepted, unknown, reasons = [], [], {}
    def omitted(symbol, reason):
        unknown.append(symbol)
        reasons[reason]=reasons.get(reason,0)+1

    for symbol,mic in sorted(member_map.items()):
        if symbol in duplicate:
            omitted(symbol,"duplicate-history")
            continue
        h=by.get(symbol)
        if h is None:
            omitted(symbol,"missing-history")
            continue
        try:
            received=instant(h.get("updated_at"))
            rows=h.get("rows")
            first,last=date_value(h.get("coverage_from")),date_value(h.get("coverage_to"))
            if (type(h.get("schema")) is not int or h.get("schema")!=1 or h.get("interval")!="1d" or h.get("complete") is not True
                    or h.get("live") is not False or h.get("source")!=HISTORY_SOURCE
                    or h.get("source_url")!="https://finance.yahoo.com/quote/"+symbol+"/history/"
                    or h.get("mic")!=mic or h.get("currency")!="USD"
                    or not listing(h.get("source_identity"),symbol,mic)
                    or h.get("adjustment")!="split-adjusted" or h.get("volume_basis")!=VOLUME_BASIS
                    or received>cutoff or last>=received.astimezone(NY).date()
                    or last!=days[-1] or first>days[0]
                    or not isinstance(rows,list) or not 2<=len(rows)<=1500
                    or len(rows)!=len(covered_sessions(first,last,1500))):
                raise ValueError("history contract")
            expected=covered_sessions(first,last,1500)
            for row,day in zip(rows,expected):
                if (not isinstance(row,Mapping) or row.get("time")!=day or row.get("bar_date")!=day
                        or not all(numeric(row.get(k)) for k in ("open","high","low","close"))
                        or not row["low"]<=min(row["open"],row["close"])<=max(row["open"],row["close"])<=row["high"]
                        or type(row.get("volume")) is not int or not 0<=row["volume"]<=MAX_SAFE_INT):
                    raise ValueError("invalid history row")
            tail=rows[-len(sessions):]
            if [r["time"] for r in tail]!=sessions:
                raise ValueError("history sessions mismatch")
            accepted.append({"ticker":symbol,"session_date":sessions[-1],"kind":"closed_regular",
                             "closes":[r["close"] for r in tail],"volume":tail[-1]["volume"]})
        except (ValueError,TypeError,OverflowError):
            omitted(symbol,"invalid-history")
    label = "Nasdaq screener/Trader" if len(origins)==2 else ("Nasdaq screener" if "screener" in origins else "Nasdaq Trader")
    source = label + (" observed listings + Yahoo history (sample only)" if accepted else " observed listings (sample only; no accepted history)")
    breadth={"schema":1,"kind":"closed_regular","adjustment":"split-adjusted",
             "universe":"Observed sample: "+source_id,
             "source":source,
             "session_date":sessions[-1],"membership_date":observed.isoformat(),
             "members":sorted(member_map),"sessions":list(sessions),"rows":accepted}
    return {"preview_only":True,"breadth":breadth,
            "coverage":{"membership_count":len(member_map),"history_rows":len(accepted),
                        "unknown_count":len(unknown),"unknown_members":unknown,"reasons":reasons,
                        "ignored_history_documents":ignored,"market_denominator":None,
                        "complete_market_verified":False}}
