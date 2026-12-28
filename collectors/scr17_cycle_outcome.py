"""SCR-17 offline cycle accounting; not a source validator, scheduler or writer."""
from datetime import datetime, timedelta, timezone
from collectors.market_calendar import session
from collectors.scr17_priority_scope import COHORTS, MAX_CLOCK, _int, plan_batch

POLICY = {"yahoo_minute": ("interval_start", 1200), "finnhub_quote": ("provider_quote_timestamp", 60)}
CLOCK_KEYS = {"ticker", "instrument_id", "mic", "currency", "source_at",
              "source_at_kind", "received_at", "session", "source_day",
              "request_started_at", "bar_end_exclusive"}


def _date(t):
    return datetime.fromtimestamp(t, timezone.utc)


def reduce_cycle(cohorts, attempts, previous, results, *, provider, cycle_id,
                 started_at, finished_at, deadline, periods, remaining_requests,
                 max_batch, verify, requests_per_symbol=1):
    """Reconstruct the authorized plan rather than trusting a supplied list.

    verify(provider, planned_identity, opaque_proof, finished_at) is the trusted
    local caller's independently validating, side-effect-free adapter. It must
    bind exact request/response and independent stable listing identity; it
    returns only CLOCK_KEYS, no prices. A string 'verified' is not proof.
    previous is this provider's prior accepted clock map, never cross-provider.
    All clocks are integer UTC seconds; no private values are persisted here.
    """
    def blocked(reason):
        return {"state": "blocked", "reason": reason, "coverage": None,
                "live": False, "cadence_guaranteed": False}

    if (not isinstance(provider, str) or provider not in POLICY or not callable(verify)
            or type(cycle_id) is not str or not 1 <= len(cycle_id) <= 96
            or not _int(started_at, 1, MAX_CLOCK)
            or not _int(finished_at, started_at, MAX_CLOCK)
            or not _int(deadline, started_at, MAX_CLOCK)
            or finished_at > deadline):
        return blocked("cycle-envelope")
    plan = plan_batch(cohorts, attempts, now=started_at, periods=periods,
                      remaining_requests=remaining_requests, max_batch=max_batch,
                      requests_per_symbol=requests_per_symbol)
    if plan["state"] == "blocked":
        return blocked("plan-blocked")
    planned = {p["instrument_id"]: p for p in plan["batch"]}
    # Include confirmed non-planned members to retain their previous clocks.
    members = {}
    for cohort in COHORTS:
        for row in cohorts[cohort]["members"]:
            members[row["instrument_id"]] = row
    if type(previous) is not dict or not set(previous) <= set(members):
        return blocked("previous-scope")
    kind, age_limit = POLICY[provider]

    def clock_ok(row, expected, cutoff):
        if (type(row) is not dict or set(row) != CLOCK_KEYS
                or any(row[k] != expected[k] for k in ("ticker", "instrument_id", "mic", "currency"))
                or row["source_at_kind"] != kind
                or not _int(row["source_at"], 1, cutoff)
                or not _int(row["received_at"], row["source_at"], cutoff)
                or not _int(row["request_started_at"], 1, row["received_at"])):
            return False
        src = row["source_at"]
        end = row["bar_end_exclusive"]
        if provider == "yahoo_minute":
            if src % 60 or not _int(end, src + 60, src + 60) or end > row["received_at"]:
                return False
        elif end is not None:
            return False
        try:
            phase, ny = session(_date(src))
            tail, tail_ny = session(_date(end) - timedelta(microseconds=1)) if end else (phase, ny)
            receipt_phase, receipt_ny = session(_date(row["received_at"]))
            return (phase != "closed" and phase == tail == receipt_phase == row["session"]
                    and ny.date() == tail_ny.date() == receipt_ny.date()
                    and row["source_day"] == ny.date().isoformat()
                    and row["received_at"] - (end or src) <= age_limit)
        except (ValueError, TypeError, OverflowError, OSError):
            return False

    for iid, row in previous.items():
        if not clock_ok(row, members[iid], started_at):
            return blocked("previous-clock")
    if type(results) is not list or len(results) > len(planned):
        return blocked("result-count")
    submitted = {}
    spent = 0
    for row in results:
        if (type(row) is not dict
                or set(row) != {"cycle_id", "instrument_id", "request_count", "proof"}
                or row["cycle_id"] != cycle_id
                or not isinstance(row["instrument_id"], str)
                or row["instrument_id"] not in planned
                or row["instrument_id"] in submitted
                or not _int(row["request_count"], 1, requests_per_symbol)):
            return blocked("unplanned-or-duplicate-result")
        submitted[row["instrument_id"]] = row
        spent += row["request_count"]
    if spent > plan["coverage"]["request_cost"]:
        return blocked("result-budget")
    clocks = {iid: dict(row) for iid, row in previous.items()}
    outcomes = {}
    for iid, target in planned.items():
        if iid not in submitted:
            outcomes[iid] = "no-result"
            continue
        item = submitted[iid]
        if item["proof"] is None:
            outcomes[iid] = "failed"
            continue
        try:
            proof = verify(provider, dict(target), item["proof"], finished_at)
        except Exception:
            # Fail closed; do not leak private payloads or provider error text.
            outcomes[iid] = "invalid-evidence"
            continue
        if not clock_ok(proof, target, finished_at):
            outcomes[iid] = "invalid-evidence"
            continue
        if proof["request_started_at"] < started_at:
            outcomes[iid] = "wrong-cycle"
            continue
        try:
            phase, ny = session(_date(finished_at))
            anchor = proof["bar_end_exclusive"] or proof["source_at"]
            if (phase != proof["session"] or ny.date().isoformat() != proof["source_day"]
                    or finished_at - anchor > age_limit):
                outcomes[iid] = "stale-or-session-changed"
                continue
        except (ValueError, TypeError, OverflowError, OSError):
            outcomes[iid] = "calendar-unavailable"
            continue
        old = previous.get(iid)
        if old is not None and (proof["source_at"] <= old["source_at"]
                                or proof["received_at"] <= old["received_at"]):
            outcomes[iid] = "replayed-or-out-of-order"
            continue
        clocks[iid] = dict(proof)
        outcomes[iid] = "accepted"
    # Observation due time is intentionally separate from attempt retry policy.
    # An unsuccessful attempt may consume provider quota but cannot advance a
    # successful-observation deadline. Caller owns actual retry history.
    observation_due = {}
    for iid in members:
        interval = min(periods[k] for k in COHORTS
                       if any(r["instrument_id"] == iid for r in cohorts[k]["members"]))
        observation_due[iid] = clocks[iid]["received_at"] + interval if iid in clocks else None
    return {"state": "preview", "provider": provider, "outcomes": outcomes,
            "accepted_clocks": clocks, "observation_due_at": observation_due,
            "coverage": {**plan["coverage"],
                         "accepted": sum(v == "accepted" for v in outcomes.values()),
                         "failed": sum(v not in {"accepted", "no-result"} for v in outcomes.values()),
                         "no_result": sum(v == "no-result" for v in outcomes.values()),
                         "reported_requests": spent,
                         "request_accounting_complete": False},
            "live": False, "cadence_guaranteed": False}
