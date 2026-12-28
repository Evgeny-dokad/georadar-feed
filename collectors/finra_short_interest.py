"""DATA-06: disabled bounded production FINRA consolidated short interest reader.

No CLI, environment secrets, token provisioning, retries, DB, or publication.
Caller must supply authorized scoped bearer and explicit transport. A preview
packet is not an attestation of listing, release date or volume basis.
"""
import hashlib
import json
import re
from collections.abc import Mapping
from datetime import date, datetime, timezone
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

ENDPOINT = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
NY = ZoneInfo("America/New_York")
FIELDS = ("symbolCode","settlementDate","marketClassCode","currentShortPositionQuantity","accountingYearMonthNumber","issueName","revisionFlag","stockSplitFlag")
REQUIRED = set(FIELDS[:6])
PAGE_LIMIT = 50
MAX_PAGES = 4
MAX_ROWS = PAGE_LIMIT * MAX_PAGES
MAX_BYTES = 256 * 1024  # deliberately below FINRA's 3MB platform limit
MAX_INT = 2**53-1


class PreviewError(ValueError):
    """Static error code only: never include credential, URLs or raw body."""


def fail(code):
    raise PreviewError(code)


def day(x):
    if not isinstance(x,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",x):
        fail("invalid-settlement")
    try:
        return date.fromisoformat(x)
    except ValueError:
        fail("invalid-settlement")


def clock_at(fn):
    try:
        v=fn()
        if not isinstance(v,datetime) or v.utcoffset() is None:
            fail("invalid-clock")
        return v.astimezone(timezone.utc)
    except PreviewError:
        raise
    except Exception:
        fail("invalid-clock")


def stamp(x):
    return x.isoformat().replace("+00:00","Z")


def text_field(x, limit=500):
    return isinstance(x,str) and 0<len(x)<=limit and x.strip()==x and not re.search(r"[\x00-\x1f\x7f]",x)


def valid_bearer(bearer):
    return isinstance(bearer,str) and 8<=len(bearer)<=8192 and re.fullmatch(r"[A-Za-z0-9._~+/=-]+",bearer) is not None


def build_request(symbol, settlement, offset=0):
    if not isinstance(symbol,str) or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,23}",symbol):
        fail("invalid-symbol")
    day(settlement)
    if type(offset) is not int or not 0<=offset<MAX_ROWS:
        fail("invalid-page-offset")
    return {"fields":list(FIELDS),"compareFilters":[
        {"fieldName":"symbolCode","fieldValue":symbol,"compareType":"EQUAL"},
        {"fieldName":"settlementDate","fieldValue":settlement,"compareType":"EQUAL"}],
        "limit":PAGE_LIMIT,"offset":offset,"async":False}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward bearer to a redirected URL.
        fail("redirect-refused")


def https_transport(*, url, headers, payload):
    """Explicit optional stdlib HTTPS transport (caller must authorize use).

    TLS default certificate verification; no HTTP redirects, proxies or
    implicit retries; bounded body read. Never logs request/response.
    """
    if url!=ENDPOINT:
        fail("wrong-endpoint")
    try:
        auth=headers.get("Authorization","")
        if set(headers)!={"Authorization","Accept","Content-Type","Data-Version"} or not auth.startswith("Bearer ") or not valid_bearer(auth[7:]) or headers["Accept"]!="application/json" or headers["Content-Type"]!="application/json" or headers["Data-Version"]!="1":
            fail("invalid-request-headers")
        filters=payload["compareFilters"]
        if payload!=build_request(filters[0]["fieldValue"],filters[1]["fieldValue"],payload["offset"]):
            fail("invalid-request-payload")
        request=Request(url,data=json.dumps(payload,separators=(",",":")).encode(),headers=headers,method="POST")
        opener=build_opener(ProxyHandler({}),NoRedirect())
        with opener.open(request,timeout=10) as response:
            return response.status,response.geturl(),list(response.headers.items()),response.read(MAX_BYTES+1)
    except HTTPError as e:
        # No body, headers, URL, or token from failed requests are returned.
        status=e.code
        e.close()
        return status,ENDPOINT,[],b""
    except PreviewError:
        raise
    except Exception:
        fail("transport-failed")


def headers_map(pairs):
    if isinstance(pairs,Mapping):
        pairs=pairs.items()
    try:
        result={}
        for k,v in pairs:
            if not isinstance(k,str) or not isinstance(v,str):
                fail("invalid-headers")
            k=k.lower()
            if k in result:
                fail("duplicate-header")
            result[k]=v
        return result
    except PreviewError:
        raise
    except Exception:
        fail("invalid-headers")


def header_int(h,key):
    v=h.get(key)
    if not isinstance(v,str) or not re.fullmatch(r"[0-9]{1,8}",v):
        fail("missing-or-invalid-pagination")
    return int(v)


def unique(pairs):
    out={}
    for k,v in pairs:
        if k in out:
            fail("duplicate-json-key")
        out[k]=v
    return out


def parse_rows(raw,symbol,settlement):
    if not isinstance(raw,bytes) or not 0<len(raw)<=MAX_BYTES:
        fail("response-size")
    def bad_constant(_):
        fail("invalid-json-number")
    try:
        rows=json.loads(raw.decode("utf-8"),object_pairs_hook=unique,parse_constant=bad_constant)
    except PreviewError:
        raise
    except (ValueError,UnicodeError,RecursionError):
        fail("invalid-json")
    if not isinstance(rows,list) or len(rows)>PAGE_LIMIT:
        fail("invalid-row-envelope")
    for x in rows:
        if not isinstance(x,dict) or not REQUIRED<=set(x)<=set(FIELDS):
            fail("wrong-or-unknown-dataset-row")
        if x["symbolCode"]!=symbol or x["settlementDate"]!=settlement:
            fail("query-row-mismatch")
        if not isinstance(x["marketClassCode"],str) or not re.fullmatch(r"[A-Z0-9]{1,12}",x["marketClassCode"]):
            fail("invalid-market-class")
        if type(x["currentShortPositionQuantity"]) is not int or not 0<=x["currentShortPositionQuantity"]<=MAX_INT:
            fail("invalid-short-shares")
        # Exact existing terminal input contract, not inferred month or issue.
        if type(x["accountingYearMonthNumber"]) is not int or x["accountingYearMonthNumber"]!=int(settlement.replace("-","")):
            fail("invalid-accounting-date")
        if not text_field(x["issueName"]) or any(x.get(k) is not None and not text_field(x[k],100) for k in ("revisionFlag","stockSplitFlag")):
            fail("invalid-issue-or-revision")
    return rows


def preview(symbol, settlement, *, bearer, transport, clock=lambda:datetime.now(timezone.utc)):
    """Run bounded exact-date/symbol query only. No token acquisition.

    HTTPS use is opt-in by explicitly passing https_transport. Caller-supplied
    transports (including fixtures) never attest actual online evidence.
    """
    if not callable(transport) or not valid_bearer(bearer):
        fail("invalid-caller-transport-or-bearer")
    payload=build_request(symbol,settlement)
    started=clock_at(clock)
    if day(settlement)>started.astimezone(NY).date():
        fail("future-settlement")
    headers={"Authorization":"Bearer "+bearer,"Accept":"application/json","Content-Type":"application/json","Data-Version":"1"}
    all_rows=[]; receipts=[]; seen=set(); issue_keys=set(); request_ids=set(); total=None; last=started
    for _ in range(MAX_PAGES):
        offset=len(all_rows)
        payload=build_request(symbol,settlement,offset)
        try:
            status,final_url,resp_headers,raw=transport(url=ENDPOINT,headers=dict(headers),payload=payload)
        except PreviewError:
            # A caller-supplied exception can contain arbitrary sensitive
            # text, even if typed PreviewError. Never propagate its text.
            fail("transport-failed")
        except Exception:
            fail("transport-failed")
        at=clock_at(clock)
        if at<last:
            fail("clock-regression")
        last=at
        if final_url!=ENDPOINT:
            fail("wrong-response-endpoint")
        if type(status) is not int or status!=200:
            fail("no-admissible-http-response")
        h=headers_map(resp_headers)
        if not re.fullmatch(r"application/json(?:\s*;\s*charset=utf-8)?",h.get("content-type",""),re.I):
            fail("unexpected-content-type")
        rid=h.get("finra-api-request-id")
        if not text_field(rid,200) or rid in request_ids or bearer in rid:
            fail("invalid-request-id")
        request_ids.add(rid)
        t,off,limit,count=(header_int(h,k) for k in ("record-total","record-offset","record-limit","total-records-on-page"))
        if t>MAX_ROWS or off!=offset or not 1<=limit<=PAGE_LIMIT or count>limit or offset+count>t or (total is not None and t!=total):
            fail("pagination-mismatch")
        if h.get("data-version") is not None and h["data-version"]!="1":
            fail("unexpected-data-version")
        total=t
        if isinstance(raw,bytes) and bearer.encode("ascii") in raw:
            fail("credential-echo-refused")
        rows=parse_rows(raw,symbol,settlement)
        if count!=len(rows) or not rows and offset<total:
            fail("truncated-or-inconsistent-page")
        for x in rows:
            if any(isinstance(v,str) and bearer in v for v in x.values()):
                fail("credential-echo-refused")
            key=json.dumps(x,sort_keys=True,separators=(",",":"),ensure_ascii=True)
            # Reappearing issue/class would make a revision ambiguous.
            issue=(x["marketClassCode"],x["issueName"])
            if key in seen or issue in issue_keys:
                fail("duplicate-or-conflicting-issue")
            seen.add(key);issue_keys.add(issue)
        receipts.append({"offset":offset,"count":count,"total":t,"request_id":rid,
                         "received_at":stamp(at),"sha256":hashlib.sha256(raw).hexdigest(),"bytes":len(raw),
                         "response_data_version":h.get("data-version")})
        all_rows.extend(rows)
        if len(all_rows)==total:
            break
    else:
        fail("page-limit-reached")
    return {"schema":"georadar.finra.consolidated-short-interest-preview.v1",
            "scope":"operator_preview_only","state":"rows" if all_rows else "empty",
            "transport":"explicit-https" if transport is https_transport else "caller-supplied-unverified",
            "source_url":ENDPOINT,"dataset":"otcMarket/consolidatedShortInterest","requested_data_version":1,
            "ticker":symbol,"settlement":settlement,"retrieved_at":stamp(last),"request_started_at":stamp(started),
            "receipts":receipts,"raw_response":all_rows,"query_rows_complete":True,"coverage_complete":False,
            "publication":None,"listing":None,"history":None,"free_float":None,"mic":None,
            "days_to_cover":None,"short_interest_pct":None,"live":False}
