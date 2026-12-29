"""CH-02 private daily chart preparation; no DB, GitHub, Drive or scheduler writes.

Run only inside an authorized private operator environment. Read a bounded
scope via stdin, use the existing exact daily-history producer, output a
private candidate envelope. Do not run this as a public feed workflow or
log its input/output. This is not proof of successful database delivery.
"""
import argparse
import json
import sys
from datetime import date, datetime, timezone

from . import ch02_daily_history as history
from .market_calendar import CALENDAR, NY

MAX_SYMBOLS = 50
MAX_INPUT = 128 * 1024
MAX_CONSECUTIVE_FAILURES = 3
MICS = frozenset(history.LISTINGS.values())


def exact_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate input key")
        obj[key] = value
    return obj


def read_scope(stream):
    data = stream.read(MAX_INPUT + 1)
    if len(data) > MAX_INPUT:
        raise ValueError("scope too large")
    return json.loads(data, object_pairs_hook=exact_object,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite input")))


def scope_members(scope):
    """Combine exact tickers; distinguish unknown watchlist from confirmed empty.

    A caller must derive membership from private authoritative records, not
    from quotes, a scanner, or a synthetic input passed as owner data.
    MIC is optional for chart display only; known MIC must agree across records.
    """
    if type(scope) is not dict or set(scope) != {"schema", "portfolio", "watchlist"} or type(scope["schema"]) is not int or scope["schema"] != 1:
        raise ValueError("invalid scope envelope")
    merged = {}
    unknown = []
    for name in ("portfolio", "watchlist"):
        section = scope[name]
        if type(section) is not dict or set(section) != {"state", "members"} or section["state"] not in ("confirmed", "unavailable") or type(section["members"]) is not list:
            raise ValueError("invalid scope section")
        if section["state"] == "unavailable":
            if section["members"]:
                raise ValueError("unavailable membership must be empty")
            unknown.append(name)
            continue
        if len(section["members"]) > MAX_SYMBOLS:
            raise ValueError("too many scope rows")
        seen = set()
        for member in section["members"]:
            if type(member) is not dict or set(member) != {"ticker", "mic"}:
                raise ValueError("invalid member")
            ticker = history.ticker_id(member["ticker"])
            mic = member["mic"]
            if mic is not None and (type(mic) is not str or mic not in MICS):
                raise ValueError("unsupported MIC")
            if ticker in seen:
                raise ValueError("duplicate member within section")
            seen.add(ticker)
            old = merged.get(ticker)
            if old is not None and mic is not None and old != mic:
                raise ValueError("conflicting scope MIC")
            merged[ticker] = old or mic
    if len(merged) > MAX_SYMBOLS:
        raise ValueError("scope exceeds fifty unique tickers")
    return merged, unknown


def prepare(scope, start, *, clock=lambda: datetime.now(timezone.utc), collector=history.collect):
    """Only fresh, exact producer outputs; independent refusal per ticker.

    This cannot grant a writer permission, validate a real membership
    snapshot, prove historical instrument ID, or bless a portfolio value.
    Source errors never manufacture bars. No retries within a batch.
    """
    members, unknown = scope_members(scope)
    day = history.clock_day(clock())
    if not list(history.days_between(start, day)):
        raise ValueError("empty covered range")
    history.regular_close(datetime.combine(day, datetime.min.time(), NY))
    if not (CALENDAR["coverage_from"] <= start.isoformat() <= CALENDAR["coverage_to"]):
        raise ValueError("uncovered start")
    docs, blocked = {}, {}
    consecutive = 0
    stopped = None
    for ticker, expected_mic in sorted(members.items()):
        if stopped or history.clock_day(clock()) != day:
            stopped = stopped or "exchange-date-changed"
            blocked[ticker] = stopped
            continue
        try:
            doc = collector(ticker, start, clock=clock)
            # The pinned producer, not labels from the operator input,
            # decides listing identity and completed-session coverage.
            if history.clock_day(clock()) != day:
                stopped = "exchange-date-changed"
                blocked[ticker] = stopped
                continue
            if doc["ticker"] != ticker or doc["currency"] != "USD" or doc["mic"] not in MICS:
                raise ValueError("producer identity")
            if expected_mic is not None and doc["mic"] != expected_mic:
                blocked[ticker] = "listing-conflict"
                consecutive = 0
                continue
            docs[ticker] = doc
            consecutive = 0
        except Exception:
            # Provider exceptions can embed URL/query/credentials. The private
            # envelope gives a safe classified refusal, never exception text.
            consecutive += 1
            blocked[ticker] = "collection-or-validation-failed"
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                stopped = "provider-failure-budget"
    state = "ready" if docs and not unknown and not blocked else "partial" if docs else "blocked"
    return {"schema": 1, "state": state, "requested_before": day.isoformat(),
            "scope_unknown": unknown, "requested": len(members),
            "prepared": len(docs), "blocked": blocked, "documents": docs,
            "writes": 0, "live": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    args = parser.parse_args()
    try:
        scope = read_scope(sys.stdin.buffer)
        # Third-party debug/warning output is not a private result channel.
        # The authorized caller must not place stderr/stdout into public logs.
        result = prepare(scope, args.start)
    except (ValueError, TypeError, KeyError):
        print('{"schema":1,"state":"blocked","reason":"invalid-scope-or-calendar","writes":0,"live":false}')
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False, separators=(",", ":")))
    return 0 if result["state"] == "ready" else 2


if __name__ == "__main__":
    raise SystemExit(main())
