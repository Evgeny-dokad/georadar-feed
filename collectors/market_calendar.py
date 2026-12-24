"""Shared US equities regular-session calendar (DATA-16 / CC-15).

Same bounded coverage/holidays/early-date contract as terminal meta/market.
Dates reviewed 2026-12-23 against both official cash equity calendars:
https://www.nyse.com/trade/hours-calendars
https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
Nasdaq Trader alert ETA2026-79 confirms Dec 24 2026 13:00 core / 17:00 extended.
The feed collects only its existing daytime window; no overnight expansion.
Refresh the snapshot from exchange sources before coverage expires or on notice
of exceptional closure. Uncovered weekdays fail closed (not a holiday claim).
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
CALENDAR = {
    "coverage_from": "2026-01-01",
    "coverage_to": "2027-12-31",
    "holidays": (
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
    ),
    "early": ("2026-11-27", "2026-12-24", "2027-11-26"),
}


def regular_close(ny):
    day = ny.date().isoformat()
    if not CALENDAR["coverage_from"] <= day <= CALENDAR["coverage_to"]:
        raise ValueError("US market calendar coverage expired or unavailable")
    if ny.weekday() >= 5 or day in CALENDAR["holidays"]:
        return None
    return 780 if day in CALENDAR["early"] else 960


def extended_end(close):
    # Configured daytime collection cutoff; early equities sessions end by 17:00.
    return 1020 if close == 780 else 1200


def session(now):
    ny = now.astimezone(NY)
    close = regular_close(ny)
    minutes = ny.hour * 60 + ny.minute
    if close is None:
        return "closed", ny
    if 240 <= minutes < 570:
        return "pre", ny
    if 570 <= minutes < close:
        return "regular", ny
    if close <= minutes < extended_end(close):
        return "post", ny
    return "closed", ny


def collection_window(now):
    ny = now.astimezone(NY)
    close = regular_close(ny)
    return close is not None and 240 <= ny.hour * 60 + ny.minute < extended_end(close) + 5


def history_window(ny):
    close = regular_close(ny)
    return close is not None and ny.hour * 60 + ny.minute >= close + 20


if __name__ == "__main__":
    print("true" if collection_window(datetime.now(timezone.utc)) else "false")
