"""Optional SCR-16 observed-scan metadata, no market census or source signature."""
import hashlib
import json
import re
from datetime import date

KEY = "scan_digest"
FIELD = "observed_scan"
HEX = re.compile(r"[0-9a-f]{64}\Z")
GROUP = re.compile(r"(?:screener|directory):(?:nasdaq|nyse|amex|arca|bats|iex)\Z")
SHAPE = {"v", "market_denominator", "complete_market_verified", "observed_candidates",
         "eligible_candidates", "collected_prices", "unique_by_source_exchange",
         "published_prices", "omitted_after_collection", "date_only_prices",
         "unknown_time_prices", "other_time_prices"}

def count(v):
    return type(v) is int and 0 <= v <= 20000

def dated(q):
    d = q.get("source_at")
    try:
        return q.get("source_at_kind") == "bar_date" and q.get("bar_date") == d and date.fromisoformat(d).isoformat() == d
    except (TypeError, ValueError):
        return False

def clock_counts(quotes):
    return {"date_only_prices": sum(dated(q) for q in quotes.values()),
            "unknown_time_prices": sum(q.get("source_at_kind") in (None, "unknown") for q in quotes.values()),
            "other_time_prices": sum(not dated(q) and q.get("source_at_kind") not in (None, "unknown") for q in quotes.values())}

def packet(latest, coverage, eligible):
    groups = coverage.get("unique_admitted_by_source_exchange")
    if coverage.get("market_denominator") is not None or coverage.get("complete_market_verified") is not False or type(groups) is not dict:
        raise ValueError("scan coverage unverified")
    data = {"v": 1, "market_denominator": None, "complete_market_verified": False,
            "observed_candidates": coverage.get("unique_admitted"),
            "eligible_candidates": eligible, "collected_prices": len(latest["quotes"]),
            "unique_by_source_exchange": {k: v.get("unique_admitted") for k,v in groups.items()}}
    return finalize(data, latest)

def finalize(data, latest):
    out = {**data, "published_prices": len(latest["quotes"]),
           "omitted_after_collection": data["collected_prices"] - len(latest["quotes"]),
           **clock_counts(latest["quotes"])}
    validate_packet(out, latest)
    return out

def validate_packet(data, latest):
    if type(data) is not dict or set(data) != SHAPE or type(data.get("v")) is not int or data["v"] != 1 or data["market_denominator"] is not None or data["complete_market_verified"] is not False:
        raise ValueError("scan packet shape")
    if any(not count(data[k]) for k in SHAPE - {"v","market_denominator","complete_market_verified","unique_by_source_exchange"}):
        raise ValueError("scan packet counts")
    groups = data["unique_by_source_exchange"]
    if type(groups) is not dict or len(groups)>12 or any(not isinstance(k,str) or not GROUP.fullmatch(k) or not count(v) for k,v in groups.items()):
        raise ValueError("scan groups")
    o,e,c,p = (data[k] for k in ("observed_candidates","eligible_candidates","collected_prices","published_prices"))
    if (sum(groups.values()) != o or not p <= c <= e <= o or p != len(latest["quotes"])
            or latest.get("n_quotes") != p or data["omitted_after_collection"] != c-p
            or ("candidate_digest" not in latest["release"] and c != p)
            or any(data[k]!=v for k,v in clock_counts(latest["quotes"]).items())
            or sum(data[k] for k in ("date_only_prices","unknown_time_prices","other_time_prices")) != p):
        raise ValueError("scan coverage mismatch")
    return data

def scan_digest(latest):
    data = validate_packet(latest[FIELD], latest)
    release = latest["release"]
    generated = latest["generated_at"]
    if not isinstance(generated,str) or not isinstance(release.get("id"),str) or not release["id"].startswith(generated+"-") or not isinstance(release.get("digest"),str) or not HEX.fullmatch(release["digest"]):
        raise ValueError("scan release identity")
    material = {"v":1,"release_id":release["id"],"generated_at":generated,
                "quote_digest":release["digest"],"observed_scan":data}
    return hashlib.sha256(json.dumps(material,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode("ascii")).hexdigest()

def bind(latest,status, data):
    latest[FIELD]=data
    latest["release"][KEY]=status[KEY]=scan_digest(latest)

def status_present(status):
    if KEY not in status:
        return False
    if not isinstance(status[KEY],str) or not HEX.fullmatch(status[KEY]) or status.get("collect_ok") is not True or status.get("publish_ok") is not True or status.get("status") not in ("ok","degraded"):
        raise ValueError("scan status proof")
    return True

def validate_pair(latest,status):
    has_latest=FIELD in latest or KEY in latest.get("release",{})
    has_status=status_present(status)
    if not has_latest and not has_status:
        return False
    if (not has_latest or not has_status or FIELD not in latest or KEY not in latest.get("release",{})
            or latest.get("v") != 2 or status.get("v") != 1
            or any(latest.get(k)!=status.get(k) for k in ("generated_at","status","n_quotes"))
            or latest["release"][KEY]!=status[KEY] or scan_digest(latest)!=status[KEY]):
        raise ValueError("scan release/status mismatch")
    return True
