"""SCR-17 disabled, pure local monitoring-batch planner (no I/O or credentials)."""
import re

COHORTS = ("portfolio", "watchlist", "selected")
TICKER = re.compile(r"[A-Z0-9]+(?:[.-][A-Z0-9]+)*\Z")
IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,31}:[A-Za-z0-9][A-Za-z0-9_.-]{1,95}\Z")
MICS = {"XNAS", "XNYS", "XASE", "ARCX"}
MAX_SCOPE = 300
MAX_CLOCK = 253402300799  # integer UTC epoch seconds, supported datetime range


def _int(x, low, high):
    return type(x) is int and low <= x <= high


def _identity(row):
    if type(row) is not dict or set(row) != {"ticker", "instrument_id", "mic", "currency", "verified"}:
        return None
    t, id_, mic = row["ticker"], row["instrument_id"], row["mic"]
    if (not isinstance(t, str) or len(t) > 20 or not TICKER.fullmatch(t)
            or not isinstance(id_, str) or not IDENT.fullmatch(id_)
            or id_.split(":", 1)[0].lower() in {"ticker", "symbol", "cik"}
            or not isinstance(mic, str) or mic not in MICS
            or row["currency"] != "USD" or row["verified"] is not True):
        return None
    return t, id_, mic, "USD"


def plan_batch(cohorts, attempts, *, now, periods, remaining_requests, max_batch,
               requests_per_symbol=1):
    """Return in-memory preview only. All times are UTC epoch seconds.

    periods are desired retry intervals, not promised quote freshness or SLA.
    attempts maps stable instrument IDs to {ticker,mic,attempted_at}. The caller
    must supply the last actual attempted request, not merely a planned one.
    """
    states = dict.fromkeys(COHORTS, "missing")
    counts = dict.fromkeys(COHORTS, None)

    def blocked(reason):
        return {"state": "blocked", "reason": reason, "cohorts": states,
                "cohort_counts": counts, "batch": [], "coverage": None}

    if (not _int(now, 1, MAX_CLOCK) or not _int(remaining_requests, 0, 100000)
            or not _int(max_batch, 1, MAX_SCOPE) or not _int(requests_per_symbol, 1, 100)
            or type(periods) is not dict or set(periods) != set(COHORTS)
            or any(not _int(periods[k], 1, 86400) for k in COHORTS)
            or not periods["portfolio"] <= periods["watchlist"] <= periods["selected"]):
        return blocked("budget-or-policy")
    if type(cohorts) is not dict or not set(cohorts) <= set(COHORTS):
        return blocked("cohort-envelope")
    groups = {}
    by_ticker = {}
    for group in COHORTS:
        obj = cohorts.get(group)
        if obj is None:
            continue
        if type(obj) is not dict or set(obj) != {"state", "members"}:
            states[group] = "invalid"
            continue
        if obj["state"] == "missing" and obj["members"] is None:
            continue
        if obj["state"] != "ready" or not isinstance(obj["members"], list) or len(obj["members"]) > MAX_SCOPE:
            states[group] = "invalid"
            continue
        members = {}
        for row in obj["members"]:
            key = _identity(row)
            if key is None or (key[1] in members and members[key[1]] != key):
                states[group] = "invalid"
                break
            members[key[1]] = key
        else:
            states[group] = "ready" if members else "empty"
            counts[group] = len(members)
            groups[group] = members
    if any(states[k] not in {"ready", "empty"} for k in COHORTS):
        return blocked("membership-unconfirmed")
    union = {}
    for group in COHORTS:
        for id_, key in groups[group].items():
            if (id_ in union and union[id_]["identity"] != key) or (key[0] in by_ticker and by_ticker[key[0]] != key):
                return blocked("identity-conflict")
            by_ticker[key[0]] = key
            union.setdefault(id_, {"identity": key, "memberships": []})["memberships"].append(group)
    if len(union) > MAX_SCOPE:
        return blocked("scope-cap")
    if type(attempts) is not dict or len(attempts) > MAX_SCOPE or not set(attempts) <= set(union):
        return blocked("attempt-envelope")
    for id_, row in attempts.items():
        key = union[id_]["identity"]
        if (type(row) is not dict or set(row) != {"ticker", "mic", "attempted_at"}
                or row["ticker"] != key[0] or row["mic"] != key[2]
                or not _int(row["attempted_at"], 1, now)):
            return blocked("attempt-conflict")
    due = []
    future = []
    for id_, rec in union.items():
        key = rec["identity"]
        memberships = rec["memberships"]
        # Earliest actual due time first; priority breaks ties. If every chosen
        # attempt is recorded, an overdue low-priority member cannot be perpetually
        # displaced by a recently attempted higher-priority one (fixed scope).
        interval = min(periods[g] for g in memberships)
        deadline = attempts[id_]["attempted_at"] + interval if id_ in attempts else 0
        if deadline <= now:
            due.append((deadline, COHORTS.index(memberships[0]), key[0], id_))
        else:
            future.append(deadline)
    due.sort()
    capacity = min(max_batch, remaining_requests // requests_per_symbol)
    chosen = due[:capacity]
    def item(entry):
        deadline, _, _, id_ = entry
        key, groups_ = union[id_]["identity"], union[id_]["memberships"]
        return {"ticker": key[0], "instrument_id": id_, "mic": key[2],
                "currency": key[3], "memberships": list(groups_),
                "due_at": deadline if deadline else None}
    batch = [item(e) for e in chosen]
    deferred = len(due) - len(batch)
    return {"state": "empty" if not union else "preview",
            "cohorts": states, "cohort_counts": counts,
            "batch": batch, "coverage": {"unique_members": len(union),
                "due": len(due), "planned": len(batch), "deferred_due": deferred,
                "not_due": len(future), "request_cost": len(batch) * requests_per_symbol,
                "capacity_items": capacity, "remaining_request_budget": remaining_requests - len(batch) * requests_per_symbol,
                "next_due_at_if_attempted": now if deferred else min(future + [
                    now + min(periods[g] for g in x["memberships"]) for x in batch
                ], default=None)},
            "cadence_guaranteed": False}
