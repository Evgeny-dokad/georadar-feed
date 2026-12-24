"""DATA-16 optional BoI FX release envelope, distinct from the quote digest.

The exact publication timestamp is supplied by BoI; the collector receipt
cannot pretend to be a trade or a rate timestamp. An old release carrying
only the quote hash never authenticates its FX object.
"""
import hashlib
import json
import math
import re
from datetime import datetime

BOI_SRC = "Bank of Israel (שער יציג)"
BOI_URL = "https://www.boi.org.il/en/economic-roles/financial-markets/exchange-rates/"
BOI_FIELDS = frozenset(("price", "chg_pct", "ts", "source_at", "received_at", "src", "url",
                        "base_currency", "quote_currency", "currency", "rate_kind"))
DIGEST_RE = re.compile(r"[a-f0-9]{64}\Z")
UTC_RE = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.([0-9]{1,7}))?Z\Z")


def instant(value):
    """Exact UTC ordering at 100 ns precision, including BoI's 7 digits."""
    match = UTC_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("invalid FX timestamp")
    date = datetime.fromisoformat(match[1])
    return date, int((match[2] or "").ljust(7, "0"))


def numeric(value, *, positive=False):
    return type(value) in (int, float) and math.isfinite(value) and (not positive or value > 0)


def fx_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def boi_record(row, received):
    if not isinstance(row, dict) or row.get("key") != "USD":
        raise ValueError("wrong BoI rate identity")
    # GetExchangeRates returns the representative foreign-currency rate in ILS.
    # Specify this direction only for the exact USD row from this API.
    p, at, chg = row.get("currentExchangeRate"), row.get("lastUpdate"), row.get("currentChange")
    if not numeric(p, positive=True) or instant(at) > instant(received):
        raise ValueError("invalid BoI rate")
    return {"price": p, "chg_pct": chg if numeric(chg) else None,
            "ts": at, "source_at": at, "received_at": received,
            "src": BOI_SRC, "url": BOI_URL, "base_currency": "USD", "quote_currency": "ILS",
            "currency": "ILS", "rate_kind": "official_representative_rate"}


def check_boi(row, generated_at):
    if (not isinstance(row, dict) or row.keys() != BOI_FIELDS or not numeric(row.get("price"), positive=True)
            or row.get("src") != BOI_SRC or row.get("url") != BOI_URL
            or row.get("base_currency") != "USD" or row.get("quote_currency") != "ILS"
            or row.get("currency") != "ILS" or row.get("rate_kind") != "official_representative_rate"
            or row.get("ts") != row.get("source_at")
            or any(k in row for k in ("retained", "retained_reason", "retained_kind", "source_at_kind", "bar_date", "_demo", "_synthetic"))
            or row.get("chg_pct") is not None and not numeric(row.get("chg_pct"))):
        raise ValueError("invalid BoI FX identity")
    generated, receipt, source = map(instant, (generated_at, row.get("received_at"), row.get("source_at")))
    if not source <= receipt <= generated:
        raise ValueError("invalid BoI FX chronology")


def validate_status_fx(status):
    if "fx_digest" in status and (not isinstance(status["fx_digest"], str) or not DIGEST_RE.fullmatch(status["fx_digest"])):
        raise ValueError("invalid FX status digest")


def validate_fx_release(latest):
    release = latest.get("release")
    if not isinstance(release, dict) or "fx_digest" not in release:
        return False  # Old release: compatible, but FX not admitted.
    digest, fx = release["fx_digest"], latest.get("usdils")
    if (not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest)
            or not isinstance(fx, dict) or any(k not in ("boi", "market") for k in fx)
            or any(not isinstance(v, dict) for v in fx.values()) or fx_digest(fx) != digest):
        raise ValueError("invalid FX release digest")
    if "boi" in fx:
        check_boi(fx["boi"], latest.get("generated_at"))
    return True


def validate_fx_pair(latest, status):
    present = validate_fx_release(latest)
    validate_status_fx(status)
    if present != ("fx_digest" in status) or present and status["fx_digest"] != latest["release"]["fx_digest"]:
        raise ValueError("FX release/status mismatch")
