"""DATA-01: opt-in, single-symbol Yahoo 1-minute bar preview. No feed writes."""
import argparse
import json
import math
import re
import sys
from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone

from market_calendar import session
import quotes_feed as producer

INTERVAL = timedelta(minutes=1)
MAX_AGE = timedelta(minutes=20)  # local preview threshold, not provider SLA
MAX_ROWS = 2000
COLS = ("Open", "High", "Low", "Close", "Volume")


def stamp(d):
    if not isinstance(d, datetime) or d.utcoffset() is None:
        raise ValueError("aware-time-required")
    return d.astimezone(timezone.utc)


def iso(d):
    return stamp(d).isoformat().replace("+00:00", "Z")


def symbol_ok(s):
    # No alias conversion, ticker lists, index, option, FX or fund requests.
    return isinstance(s, str) and re.fullmatch(r"[A-Z]{1,5}", s) is not None


def base(symbol, state, received=None, reason=None):
    return {"schema":"georadar.yahoo.intraday-preview.v1","state":state,"reason":reason,
            "symbol":symbol,"received_at":iso(received) if received is not None else None,
            "live":False,"entitlement_verified":False,"source":"Yahoo Finance via yfinance (1m bar; delay unknown)",
            "source_url":f"https://finance.yahoo.com/quote/{symbol}" if symbol_ok(symbol) else None,
            "observation":None}


def normalize(symbol, bars, metadata, received):
    """Select newest complete, positive-volume 1m bar of current session only.

    yfinance's timezone-aware index labels the bar start; derived interval
    end is not the last-trade timestamp or evidence of venue execution.
    """
    if not symbol_ok(symbol):
        return base(None,"invalid",reason="invalid-symbol")
    try:
        received=stamp(received)
        current,ny = session(received)
    except (ValueError, TypeError, OverflowError):
        return base(symbol,"invalid",reason="unknown-clock-or-calendar")
    if current == "closed":
        return base(symbol,"closed",received,"market-window-closed")
    if not isinstance(metadata,Mapping) or metadata.get("dataGranularity")!="1m":
        return base(symbol,"invalid",received,"missing-exact-interval-metadata")
    listing=producer._source_listing(symbol,metadata)
    if not listing:
        return base(symbol,"invalid",received,"listing-not-confirmed")
    mic,exchange=listing
    try:
        n=len(bars)
        if not 0 < n <= MAX_ROWS:
            return base(symbol,"unavailable",received,"empty-or-oversize-bars")
        selected=bars[list(COLS)]
        # Actual pandas frame path. Column/index duplicates and a wrong
        # shape must not produce a quote.
        if list(selected.columns)!=list(COLS) or len(selected)!=n:
            return base(symbol,"invalid",received,"ambiguous-bar-shape")
        rows=list(selected.itertuples(index=True,name=None))
        if len(rows)!=n:
            return base(symbol,"invalid",received,"ambiguous-bar-shape")
    except (TypeError, AttributeError, ValueError, KeyError):
        return base(symbol,"invalid",received,"invalid-bar-shape")
    seen={}
    duplicates=set()
    skipped=Counter()
    eligible=0
    for row in rows:
        if not isinstance(row,tuple) or len(row)!=6:
            skipped["malformed"]+=1;continue
        try:
            d=stamp(row[0])
            if d.second or d.microsecond or getattr(row[0],"nanosecond",0):
                raise ValueError("unaligned")
            if d in seen or d in duplicates:
                if d in seen:
                    prior=seen.pop(d)
                    if prior is not None:
                        eligible-=1
                duplicates.add(d)
                skipped["duplicate"]+=1
                continue
            # Track all timestamped rows even if later rejected; a second
            # row with same timestamp must not revive a malformed bar.
            seen[d]=None
            e=d+INTERVAL
            if d>received or e>received:
                skipped["incomplete-or-future"]+=1;continue
            bar_session,bar_ny=session(d)
            tail_session,tail_ny=session(e-timedelta(microseconds=1))
            if bar_ny.date()!=ny.date() or bar_session!=current or tail_session!=bar_session or tail_ny.date()!=bar_ny.date():
                skipped["outside-current-session"]+=1;continue
            if received-e>MAX_AGE:
                skipped["stale"]+=1;continue
            # Numeric strings and booleans are not provider OHLCV scalars.
            if any(isinstance(v,(str,bytes,bool)) or type(v).__name__=="bool_" for v in row[1:]):
                raise ValueError("nonnumeric")
            o,h,l,c,v=(float(x) for x in row[1:])
            if not all(math.isfinite(x) for x in (o,h,l,c,v)) or l<=0 or h<max(o,c,l) or l>min(o,c,h) or v<=0 or v>9007199254740991 or not v.is_integer():
                raise ValueError("invalid OHLCV")
            seen[d]={"bar_start":iso(d),"bar_end_exclusive":iso(e),"source_at":iso(d),"source_at_kind":"interval_start",
                     "bar_interval_seconds":60,"bar_date":bar_ny.date().isoformat(),"session":bar_session,
                     "open":o,"high":h,"low":l,"close":c,"volume":int(v),
                     "source_age_seconds_since_bar_end":(received-e).total_seconds(),
                     "last_trade_at":None,"nbbo":None,"price_basis":"provider OHLCV, no auto_adjust/back_adjust/repair; split basis unverified"}
            eligible+=1
        except (TypeError, ValueError, OverflowError):
            skipped["malformed"]+=1
    valid={d:r for d,r in seen.items() if r is not None}
    if not valid:
        return {**base(symbol,"unavailable",received,"no-eligible-completed-bar"),"session":current,"seen":n,"skipped":dict(skipped)}
    return {**base(symbol,"ready",received),"session":current,"seen":n,"eligible":eligible,
            "skipped":dict(skipped),"duplicate_timestamps":len(duplicates),"coverage_complete":False,
            "currency":metadata["currency"],"mic":mic,"exchange":exchange,
            "source_identity":{"kind":"yahoo_chart_listing",**{k:metadata[k] for k in producer._YF_METADATA_FIELDS}},
            "observation":valid[max(valid)]}


def collect(symbol,clock=lambda:datetime.now(timezone.utc)):
    """One explicit Ticker.history request using pinned library and cached metadata."""
    if not symbol_ok(symbol):
        return base(None,"invalid",reason="invalid-symbol")
    if getattr(producer.yf,"__version__",None)!=producer._YF_VERSION:
        return base(symbol,"unavailable",reason="unverified-yfinance-version")
    try:
        started=stamp(clock())
        current,_=session(started)
    except (ValueError,TypeError,OverflowError):
        return base(symbol,"invalid",reason="unknown-clock-or-calendar")
    if current=="closed":
        return base(symbol,"closed",started,"market-window-closed")
    try:
        ticker=producer.yf.Ticker(symbol)
        bars=ticker.history(period="1d",interval="1m",start=None,end=None,prepost=True,
                            actions=False,auto_adjust=False,back_adjust=False,repair=False,
                            rounding=False,keepna=True,timeout=10,raise_errors=True)
        received=stamp(clock())
        if received<started:
            return base(symbol,"invalid",reason="clock-regression")
        # This is the exact same-response cache path already used by the
        # pinned daily collector, not info/history_metadata lazy properties.
        raw=getattr(getattr(ticker,"_price_history",None),"_history_metadata",None)
        fields=(*producer._YF_METADATA_FIELDS,"dataGranularity")
        metadata={k:raw[k] for k in fields if k in raw} if isinstance(raw,dict) else None
    except Exception:
        return base(symbol,"unavailable",reason="provider-request-failed")
    return {**normalize(symbol,bars,metadata,received),"request_started_at":iso(started)}


def main(argv=None):
    p=argparse.ArgumentParser(description="Disabled-by-default Yahoo single-symbol 1m bar preview (stdout only)")
    p.add_argument("symbol")
    a=p.parse_args(argv)
    r=collect(a.symbol)
    print(json.dumps(r,allow_nan=False,sort_keys=True))
    return 0 if r["state"]=="ready" else 2


if __name__=="__main__":
    sys.exit(main())
