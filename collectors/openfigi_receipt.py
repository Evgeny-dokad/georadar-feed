"""DATA-09: disabled point-in-time OpenFIGI mapping receipt preview.

No HTTP, registry writes, temporal aliases, issuer inference or authentication.
The caller acquires the exact request, response bytes and receipt via the
official HTTPS API; digest matching alone cannot prove that acquisition.
"""
import hashlib
import json
import re

from collectors.instrument_registry import NY, TICKER, instant, no_duplicates

URL = "https://api.openfigi.com/v3/mapping"
MIC = {"XNAS", "XNYS", "XASE", "ARCX"}
MAX_JOBS = 10  # documented unauthenticated mapping batch limit
MAX_REQUEST = 8192
MAX_RESPONSE = 250_000
HEX = re.compile(r"[0-9a-f]{64}\Z")
FIGI = re.compile(r"[B-DF-HJ-NP-TV-Z]{2}G[B-DF-HJ-NP-TV-Z0-9]{8}[0-9]\Z")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z")
JOB_FIELDS = {"idType", "idValue", "micCode", "currency", "marketSecDes", "securityType2"}
RESULT_FIELDS = {"figi", "name", "ticker", "exchCode", "compositeFIGI", "securityType",
                 "marketSector", "shareClassFIGI", "securityType2", "securityDescription"}
META_FIELDS = {"source_url", "request_at", "received_at", "http_status",
               "request_sha256", "response_sha256"}


class Blocked(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise Blocked(code)


def valid_figi(value):
    """Validate syntax and FIGI Modulus-10 double-add-double check digit."""
    if not isinstance(value, str) or not FIGI.fullmatch(value):
        return False
    total = 0
    for i, ch in enumerate(value[:11]):
        n = int(ch) if ch.isdigit() else ord(ch) - ord("A") + 10
        n *= 1 if i % 2 == 0 else 2
        total += n // 10 + n % 10
    return (10 - total % 10) % 10 == int(value[-1])


def stamp(value):
    require(isinstance(value, str) and STAMP.fullmatch(value), "receipt-invalid")
    return instant(value)


def strict_json(raw, limit):
    require(isinstance(raw, bytes) and 0 < len(raw) <= limit, "body-size")
    def invalid_constant(_):
        raise Blocked("json-constant")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates,
                      parse_constant=invalid_constant)


def pin(raw, digest):
    require(isinstance(digest, str) and HEX.fullmatch(digest)
            and hashlib.sha256(raw).hexdigest() == digest, "digest-mismatch")


def request_jobs(raw):
    jobs = strict_json(raw, MAX_REQUEST)
    require(isinstance(jobs, list) and 0 < len(jobs) <= MAX_JOBS, "job-count")
    keys = set()
    for j in jobs:
        require(isinstance(j, dict) and set(j) == JOB_FIELDS, "job-shape")
        t, mic = j["idValue"], j["micCode"]
        require(j["idType"] == "TICKER" and isinstance(t, str) and TICKER.fullmatch(t)
                and isinstance(mic, str) and mic in MIC and j["currency"] == "USD"
                and j["marketSecDes"] == "Equity" and j["securityType2"] == "Common Stock",
                "job-filter")
        require(t not in keys, "duplicate-ticker-job")
        keys.add(t)
    return jobs


def small_text(value):
    return (isinstance(value, str) and 0 < len(value) <= 160
            and value == value.strip() and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def result_for(job, result):
    require(isinstance(result, dict), "result-shape")
    if set(result) in ({"warning"}, {"error"}):
        require(small_text(next(iter(result.values()))), "result-shape")
        return None, "no-result" if "warning" in result else "provider-error"
    require(set(result) == {"data"} and isinstance(result["data"], list), "result-shape")
    candidates = result["data"]
    if len(candidates) != 1:
        return None, "ambiguous-or-empty"
    row = candidates[0]
    require(isinstance(row, dict) and set(row) == RESULT_FIELDS, "candidate-shape")
    if (row["ticker"] != job["idValue"] or row["marketSector"] != "Equity"
            or row["securityType"] != "Common Stock" or row["securityType2"] != "Common Stock"
            or not all(small_text(row[k]) for k in ("name", "ticker", "exchCode", "securityDescription"))):
        return None, "candidate-filter-conflict"
    figi, comp, share = (row[k] for k in ("figi", "compositeFIGI", "shareClassFIGI"))
    if not all(valid_figi(v) for v in (figi, comp, share)):
        return None, "figi-invalid"
    # A composite result does not establish a distinct venue-level FIGI.
    # The API echoes exchCode, not MIC or currency: preserve query constraints,
    # never reconstruct MIC from exchCode or promote any level to issuer ID.
    if len({figi, comp, share}) != 3:
        return None, "figi-levels-not-distinct"
    return {"ticker": job["idValue"], "requested_mic": job["micCode"],
            "requested_currency": job["currency"], "provider_exch_code": row["exchCode"],
            "figi": figi, "composite_figi": comp, "share_class_figi": share,
            "state": "mapping_candidate_only"}, None


def preview(request_raw, response_raw, metadata, now, mode):
    """Replay an explicitly supplied exact receipt; never produce an attestation."""
    try:
        require(mode in ("synthetic", "caller-receipt"), "mode-invalid")
        require(isinstance(metadata, dict) and set(metadata) == META_FIELDS, "metadata-shape")
        require(metadata["source_url"] == URL and type(metadata["http_status"]) is int
                and metadata["http_status"] == 200, "source-or-status")
        req_at, rec_at, cutoff = (stamp(x) for x in (metadata["request_at"], metadata["received_at"], now))
        require(req_at <= rec_at <= cutoff and req_at.astimezone(NY).date()
                == rec_at.astimezone(NY).date() == cutoff.astimezone(NY).date(), "receipt-invalid")
        jobs = request_jobs(request_raw)
        results = strict_json(response_raw, MAX_RESPONSE)
        pin(request_raw, metadata["request_sha256"]); pin(response_raw, metadata["response_sha256"])
        require(isinstance(results, list) and len(results) == len(jobs), "result-count")
        rows, skipped, seen = [], {}, set()
        for i, (j, result) in enumerate(zip(jobs, results)):
            row, reason = result_for(j, result)
            if reason:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            require(row["figi"] not in seen, "duplicate-venue-figi")
            seen.add(row["figi"])
            row["job_index"] = i
            if mode == "synthetic":
                row["_synthetic"] = True
            rows.append(row)
        return {"schema": "georadar.openfigi-mapping-receipt-preview.v1",
                "state": "candidate-only-preview", "source_url": URL, "mode": mode,
                "request_at": metadata["request_at"], "received_at": metadata["received_at"],
                "request_sha256": metadata["request_sha256"],
                "response_sha256": metadata["response_sha256"],
                "rows": rows, "skipped": skipped, "registry_admission": False,
                "write_enabled": False}
    except Blocked as e:
        return {"state": "blocked", "code": str(e), "rows": [], "registry_admission": False,
                "write_enabled": False}
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        return {"state": "blocked", "code": "invalid-proof", "rows": [], "registry_admission": False,
                "write_enabled": False}
