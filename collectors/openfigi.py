"""DATA-09 opt-in official OpenFIGI receipt fetch; stdout only.

No scheduler, registry, credentials, database, quote writer or automatic
watchlist discovery. Invoke explicitly with chosen mapping jobs.
"""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import http.client
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

from collectors import openfigi_receipt as receipt

TIMEOUT = 15


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def blocked(code, status=None):
    out = {"state": "blocked", "code": code, "registry_admission": False,
           "write_enabled": False}
    if type(status) is int and 100 <= status <= 599:
        out["http_status"] = status
    return out


def bad_status(status):
    return blocked("rate-limit-stop" if status == 429 else "http-status-stop", status)


def header_once(headers, name):
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        values = get_all(name, [])
        if len(values) > 1:
            raise ValueError("ambiguous response headers")
        return values[0] if values else None
    return headers.get(name)


def fetch_preview(request_raw, *, opener=None, clock=utc_now):
    """One bounded POST to a fixed official endpoint; never retry.

    The opener and clock are dependency-injection seams for offline tests.
    The CLI always uses the fixed URL, stdlib HTTPS, and no redirect handler.
    """
    try:
        receipt.request_jobs(request_raw)  # validation before external call
        requested_at = clock()
        receipt.stamp(requested_at)
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        return blocked("request-invalid")

    req = urllib.request.Request(receipt.URL, data=request_raw, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json"})
    try:
        client = opener if opener is not None else urllib.request.build_opener(NoRedirect())
        with client.open(req, timeout=TIMEOUT) as response:
            status = response.status
            if type(status) is not int or status != 200:
                return bad_status(status)
            if response.geturl() != receipt.URL:
                return blocked("response-url-conflict")
            content_type = header_once(response.headers, "Content-Type")
            if not isinstance(content_type, str) or content_type.split(";", 1)[0].strip().lower() != "application/json":
                return blocked("response-content-type")
            encoding = header_once(response.headers, "Content-Encoding")
            if encoding not in (None, "", "identity"):
                return blocked("response-encoding")
            length = header_once(response.headers, "Content-Length")
            if length is not None:
                if (not isinstance(length, str) or not length.isascii() or not length.isdecimal()
                        or len(length) > 9 or not 0 < int(length) <= receipt.MAX_RESPONSE):
                    return blocked("response-size")
            body = response.read(receipt.MAX_RESPONSE + 1)
            if not isinstance(body, bytes) or not 0 < len(body) <= receipt.MAX_RESPONSE:
                return blocked("response-size")
            if length is not None and len(body) != int(length):
                return blocked("response-size")
            received_at = clock()
    except urllib.error.HTTPError as e:
        e.close()
        return bad_status(e.code)
    except (OSError, http.client.HTTPException, ValueError, TypeError, AttributeError, OverflowError):
        return blocked("transport-unavailable")

    meta = {"source_url": receipt.URL, "http_status": 200,
            "request_at": requested_at, "received_at": received_at,
            "request_sha256": hashlib.sha256(request_raw).hexdigest(),
            "response_sha256": hashlib.sha256(body).hexdigest()}
    preview = receipt.preview(request_raw, body, meta, received_at, "caller-receipt")
    if preview.get("state") != "candidate-only-preview":
        return blocked(preview.get("code", "receipt-unverified"))
    # Emit both original byte strings as base64 so their hashes can be tested
    # without reserializing either JSON document. The result stays local
    # stdout. It is not a registry packet or attestation.
    return {"schema": "georadar.openfigi-fetch-preview.v1",
            "state": "candidate-only-preview",
            "receipt": {"metadata": meta,
                        "request_b64": base64.b64encode(request_raw).decode("ascii"),
                        "response_b64": base64.b64encode(body).decode("ascii")},
            "preview": preview, "registry_admission": False, "write_enabled": False}


def main(argv=None, *, fetch=fetch_preview):
    parser = argparse.ArgumentParser(description="Opt-in point-in-time OpenFIGI mapping receipt preview")
    parser.add_argument("--jobs-file", required=True,
                        help="Explicit JSON mapping jobs file, or - for explicit stdin")
    args = parser.parse_args(argv)
    try:
        if args.jobs_file == "-":
            jobs = sys.stdin.buffer.read(receipt.MAX_REQUEST + 1)
        else:
            with Path(args.jobs_file).open("rb") as file:
                jobs = file.read(receipt.MAX_REQUEST + 1)
    except (OSError, ValueError):
        result = blocked("jobs-file-unavailable")
    else:
        result = fetch(jobs)
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if result.get("state") == "candidate-only-preview" else 2


if __name__ == "__main__":
    raise SystemExit(main())
