"""DATA-10: disabled read-only USAspending contract-detail preview.

Strictly civilian archive pilot: NARA office supplies and medical/safety
supplies only. No network, persistence, ticker association or scheduler.
Caller must independently establish HTTPS transport and request identity.
"""
import datetime as dt
import decimal
import hashlib
import json
import re

ROOT = "https://api.usaspending.gov/api/v2/awards/"
MAX_BYTES = 1000000
ID = re.compile(r"CONT_AWD_[A-Za-z0-9_-]{5,106}\Z")
PIID = re.compile(r"[A-Za-z0-9-]{1,45}\Z")
UEI = re.compile(r"[A-Z0-9]{12}\Z")

def pairs(items):
    out = {}
    for k, v in items:
        if k in out:
            raise ValueError("duplicate JSON key")
        out[k] = v
    return out

def invalid(_):
    raise ValueError("nonfinite number")

def clock(s):
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", s):
        raise ValueError("clock")
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))

def money(v):
    if v is None:
        return None
    if type(v) not in (int, decimal.Decimal):
        raise ValueError("money")
    d = decimal.Decimal(v)
    if not d.is_finite() or abs(d) > 90000000000000 or d.quantize(decimal.Decimal(".01")) != d:
        raise ValueError("money")
    return format(d.quantize(decimal.Decimal(".01")), "f")

def period_dates(row, received):
    """Preserve source dates without converting a legacy local time to an instant."""
    period = row.get("period_of_performance")
    if period is None:
        return None
    if not isinstance(period, dict):
        raise ValueError("performance period")
    result = {}
    for key in ("start_date", "end_date", "potential_end_date", "last_modified_date"):
        value = period.get(key)
        if value is None:
            result[key] = None
            continue
        if not isinstance(value, str) or not re.fullmatch(
                r"\d{4}-\d\d-\d\d(?: \d\d:\d\d:\d\d)?", value):
            raise ValueError("performance date")
        if len(value) > 10:
            dt.datetime.fromisoformat(value)
            if key != "last_modified_date" and value[10:] != " 00:00:00":
                raise ValueError("non-midnight performance date")
        day = dt.date.fromisoformat(value[:10])
        if key == "last_modified_date" and day > received.astimezone(dt.timezone.utc).date():
            raise ValueError("future modification date")
        result[key] = value
    dates = [result[k][:10] for k in ("start_date", "end_date", "potential_end_date") if result[k] is not None]
    if dates != sorted(dates):
        raise ValueError("conflicting performance period")
    return result


def preview_detail(raw, *, endpoint, expected_award_id, received_at, now):
    if not isinstance(expected_award_id, str) or not ID.fullmatch(expected_award_id) or endpoint != ROOT + expected_award_id + "/":
        raise ValueError("request identity")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("response size")
    received = clock(received_at)
    if received > clock(now):
        raise ValueError("future receipt")
    row = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_float=decimal.Decimal, parse_constant=invalid)
    if not isinstance(row, dict) or row.get("_demo") is True or row.get("_synthetic") is True or row.get("category") != "contract" or row.get("type") not in ("A", "B", "C", "D"):
        raise ValueError("contract type")
    piid = row["piid"]
    if row.get("generated_unique_award_id") != expected_award_id or not isinstance(piid, str) or not PIID.fullmatch(piid) or not expected_award_id.startswith("CONT_AWD_" + piid + "_"):
        raise ValueError("response identity")
    internal = row["id"]
    if type(internal) is not int or not 0 < internal <= 2**53-1:
        raise ValueError("internal id")
    for field in ("awarding_agency", "funding_agency"):
        agency = row[field]["toptier_agency"]
        if agency.get("code") != "088" or agency.get("name") != "National Archives and Records Administration":
            raise ValueError("outside civilian pilot")
    psc = row["latest_transaction_contract_data"]["product_or_service_code"]
    if psc not in ("7510", "6515"):
        raise ValueError("outside civilian pilot")
    recipient = row["recipient"]
    if recipient.get("_demo") is True or recipient.get("_synthetic") is True:
        raise ValueError("synthetic recipient")
    name = recipient["recipient_name"]
    uei = recipient.get("recipient_uei")
    if not isinstance(name, str) or not name.strip() or len(name) > 200 or any(ord(c) < 32 or c in "<>" for c in name):
        raise ValueError("recipient")
    if uei is not None and (not isinstance(uei, str) or not UEI.fullmatch(uei)):
        raise ValueError("recipient UEI")
    signed = row["date_signed"]
    if signed is not None:
        if not isinstance(signed, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", signed) or dt.date.fromisoformat(signed) > received.astimezone(dt.timezone.utc).date():
            raise ValueError("signed date")
    # Preserve distinct source fields, including zeros, nulls and negative obligations.
    # Never infer transaction delta, payments, issuer or publication date.
    values = {k: money(row[k]) for k in ("base_exercised_options", "base_and_all_options", "total_obligation", "total_outlay")}
    if values["total_obligation"] is None or values["base_and_all_options"] is None:
        raise ValueError("missing required amount")
    return {"generated_award_id": expected_award_id, "award_id": piid, "source_internal_id": internal,
            "recipient_name_reported": name, "recipient_uei_reported": uei,
            "contract_type_reported": row["type"], "signed_date": signed,
            "publication_date": None, "currency": "USD", "source_amounts": values,
            "civilian_scope": {"awarding_agency_code": "088", "funding_agency_code": "088",
                                "psc_reported": psc, "recipient_scope": "prime_award_recipient"},
            "period_of_performance_reported": period_dates(row, received),
            "url": "https://www.usaspending.gov/award/" + expected_award_id,
            "source_endpoint": endpoint, "received_at": received_at,
            "raw_sha256": hashlib.sha256(raw).hexdigest(),
            "issuer_attribution_verified": False, "ticker": None,
            "write_authorized": False}
