"""DATA-04: disabled, raw-response-only Alpaca IEX reserve preview.

No network, credentials, fallback, database, file writes, or activation.
Caller receipts and independent identity/entitlement evidence are prerequisites,
not authenticated by this offline validator. Never emits a production quote row.
"""
import hashlib
import json
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit
from .market_calendar import session

MAX_RESPONSE = 256 * 1024
MAX_IDENTITY = 16 * 1024
MAX_OBSERVATION_NS = 30_000_000_000
MAX_RECEIPT_NS = 15_000_000_000
MAX_ATTESTATION_NS = 86_400_000_000_000
NANO = 1_000_000_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
TAPES = {"XNYS": "A", "ARCX": "B", "XASE": "B", "XNAS": "C"}
SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,7}(?:[.-][A-Z0-9]{1,3})?")
ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,31}:[A-Za-z0-9][A-Za-z0-9_.-]{1,95}")
HEX = re.compile(r"[a-f0-9]{64}")
STAMP = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z")
IDENTITY_HOSTS = {"www.nasdaq.com", "www.nasdaqtrader.com", "www.nyse.com"}
RECEIPT_FIELDS = {"requested_url", "response_url", "status", "content_type", "received_at", "sha256"}
IDENTITY_FIELDS = {"schema","kind","instrument_id","ticker","mic","currency","asset_class","active","verified","valid_from","valid_to","observed_at","source_url"}
IDENTITY_RECEIPT_FIELDS = {"received_at","sha256"}
ENTITLEMENT_FIELDS = {"schema","feed","plan","environment","access_state","verified","checked_at","evidence_sha256"}
QUOTE_FIELDS = {"t","ax","ap","as","bx","bp","bs","c","z"}
TRADE_FIELDS = {"t","x","p","s","c","i","z"}


def _fail(code):
    raise ValueError(code)


def _exact(obj, fields):
    return isinstance(obj, dict) and set(obj) == fields


def _unique(pairs):
    out = {}
    for k,v in pairs:
        if k in out:
            _fail("duplicate-json-key")
        out[k] = v
    return out


def _bad_constant(_):
    _fail("invalid-number")


def _read(raw, max_size):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= max_size:
        _fail("response-size")
    try:
        result=json.loads(raw.decode("utf-8",errors="strict"), object_pairs_hook=_unique,
                          parse_float=Decimal, parse_int=int, parse_constant=_bad_constant)
    except (UnicodeError, RecursionError, OverflowError, TypeError):
        _fail("invalid-json")
    if not isinstance(result,dict):
        _fail("invalid-json")
    return result


def _stamp(s):
    if not isinstance(s,str):
        _fail("invalid-clock")
    m=STAMP.fullmatch(s)
    if not m:
        _fail("invalid-clock")
    t=datetime.fromisoformat(m[1]+"+00:00")
    if t.strftime("%Y-%m-%dT%H:%M:%S") != m[1]:
        _fail("invalid-clock")
    delta=t-EPOCH
    return (delta.days*86400+delta.seconds)*NANO+int((m[2] or "").ljust(9,"0") or "0"), t


def _day(s):
    if not isinstance(s,str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}",s):
        _fail("invalid-date")
    return date.fromisoformat(s)


def _digest(raw,supplied):
    if not isinstance(supplied,str) or not HEX.fullmatch(supplied) or hashlib.sha256(raw).hexdigest()!=supplied:
        _fail("receipt-digest")


def _source_url(value):
    if not isinstance(value,str) or len(value)>500:
        _fail("identity-source")
    u=urlsplit(value)
    if (u.scheme!="https" or u.hostname not in IDENTITY_HOSTS or u.netloc!=u.hostname or
        not re.fullmatch(r"/[A-Za-z0-9_./-]+",u.path) or ".." in u.path or u.query or u.fragment or "\\" in value or
        any(ord(c)<32 or ord(c)>126 for c in value)):
        _fail("identity-source")
    return value


def _identity(raw,receipt,symbol,observation_ns,now_ns,market_day):
    x=_read(raw,MAX_IDENTITY)
    if not _exact(x,IDENTITY_FIELDS) or not _exact(receipt,IDENTITY_RECEIPT_FIELDS):
        _fail("identity-evidence")
    _digest(raw,receipt["sha256"])
    ident=x["instrument_id"]
    if (x["schema"]!="georadar.data09.identity-receipt.v1" or x["kind"]!="independent_temporal_registry" or
        x["ticker"]!=symbol or not isinstance(ident,str) or not ID.fullmatch(ident) or
        ident.split(":",1)[0].lower() in {"ticker","symbol","cik","test","demo","synthetic","unknown","alpaca"} or
        not isinstance(x["mic"],str) or x["mic"] not in TAPES or x["currency"]!="USD" or x["asset_class"]!="us_equity" or
        x["active"] is not True or x["verified"] is not True):
        _fail("identity-evidence")
    if not _day(x["valid_from"])<=market_day<_day(x["valid_to"]):
        _fail("identity-date")
    observed_ns,_=_stamp(x["observed_at"]); received_ns,_=_stamp(receipt["received_at"])
    if not observed_ns<=received_ns<=observation_ns or now_ns-observed_ns>MAX_ATTESTATION_NS:
        _fail("identity-clock")
    _source_url(x["source_url"])
    return x


def _entitlement(x,observation_ns,now_ns):
    if (not _exact(x,ENTITLEMENT_FIELDS) or x["schema"]!="georadar.alpaca.entitlement-attestation.v1" or
        x["feed"]!="iex" or x["plan"]!="basic" or x["environment"]!="production_market_data" or
        x["access_state"]!="authorized" or x["verified"] is not True or
        not isinstance(x["evidence_sha256"],str) or not HEX.fullmatch(x["evidence_sha256"])):
        _fail("entitlement-evidence")
    checked_ns,_=_stamp(x["checked_at"])
    if checked_ns>observation_ns or now_ns-checked_ns>MAX_ATTESTATION_NS:
        _fail("entitlement-clock")


def _price(x):
    if type(x) not in (int,Decimal):
        _fail("invalid-price")
    v=Decimal(x)
    if not v.is_finite() or not 0<v<=Decimal("1000000000") or len(v.as_tuple().digits)>20 or not -8<=v.as_tuple().exponent<=8:
        _fail("invalid-price")
    return format(v,"f"),v


def _integer(x,limit):
    if type(x) is not int or not 0<x<=limit:
        _fail("invalid-size-or-id")
    return x


def _payload(kind,symbol,row):
    # Narrow known regular-condition subset. Unrecognized fields/conditions,
    # corrections and trade reporting facilities are not interpreted.
    if kind=="quote":
        if not _exact(row,QUOTE_FIELDS) or row["ax"]!="V" or row["bx"]!="V" or row["c"]!=["R"]:
            _fail("quote-venue-or-condition")
        bid,b=_price(row["bp"]);ask,a=_price(row["ap"])
        if b>a:
            _fail("crossed-quote")
        return {"kind":"single_venue_bid_ask","bid_decimal":bid,"ask_decimal":ask,
                "bid_size_shares":_integer(row["bs"],2**32-1),"ask_size_shares":_integer(row["as"],2**32-1)}
    if not _exact(row,TRADE_FIELDS) or row["x"]!="V" or row["c"]!=(["@"] if row["z"]=="C" else [" "]):
        _fail("trade-venue-or-condition")
    price,_=_price(row["p"])
    return {"kind":"single_venue_reported_trade","trade_price_decimal":price,
            "size_shares":_integer(row["s"],2**32-1),"exchange_trade_id":_integer(row["i"],2**63-1)}


def preview(raw,*,kind,symbol,receipt,identity_raw,identity_receipt,entitlement,now):
    """Validate one exact response and independent caller attestations.
    Always a preview; no entitlement or receipt authentication is inferred.
    """
    if kind not in ("quote","trade") or not isinstance(symbol,str) or not SYMBOL.fullmatch(symbol):
        _fail("invalid-selector")
    outer=kind+"s"
    url=f"https://data.alpaca.markets/v2/stocks/{outer}/latest?symbols={symbol}&feed=iex&currency=USD"
    if (not _exact(receipt,RECEIPT_FIELDS) or receipt["requested_url"]!=url or receipt["response_url"]!=url or
        type(receipt["status"]) is not int or receipt["status"]!=200 or receipt["content_type"]!="application/json"):
        _fail("response-receipt")
    envelope=_read(raw,MAX_RESPONSE)
    _digest(raw,receipt["sha256"])
    if set(envelope) not in ({outer},{outer,"currency"}) or "currency" in envelope and envelope["currency"]!="USD" or not _exact(envelope[outer],{symbol}):
        _fail("response-symbol-or-currency")
    row=envelope[outer][symbol]
    if not isinstance(row,dict):
        _fail("response-row")
    observation_ns,observed=_stamp(row.get("t"))
    received_ns,received=_stamp(receipt["received_at"])
    now_ns,current=_stamp(now)
    if not observation_ns<=received_ns<=now_ns or now_ns-observation_ns>MAX_OBSERVATION_NS or now_ns-received_ns>MAX_RECEIPT_NS:
        _fail("stale-or-future")
    now_session,ny=session(current)
    obs_session,obs_ny=session(observed)
    receipt_session,rec_ny=session(received)
    if now_session!="regular" or obs_session!="regular" or receipt_session!="regular" or not (ny.date()==obs_ny.date()==rec_ny.date()):
        _fail("session")
    ident=_identity(identity_raw,identity_receipt,symbol,observation_ns,now_ns,ny.date())
    _entitlement(entitlement,observation_ns,now_ns)
    if row.get("z")!=TAPES[ident["mic"]]:
        _fail("listing-tape-mismatch")
    observation=_payload(kind,symbol,row)
    return {"schema":"georadar.alpaca.iex.reserve-preview.v1","state":"offline_preview",
            "source_label":"Alpaca IEX (single venue; not consolidated)",
            "feed":"iex","entitlement_attestation":"basic_iex_caller_supplied",
            "authentication_verified":False,"identity_authenticated":False,
            "receipt_authenticated":False,"live":False,"nbbo":False,"full_market":False,
            "production_ready":False,"portfolio_eligible":False,"automatic_fallback":False,
            "market_halt_checked":False,"symbol":symbol,"instrument_id":ident["instrument_id"],
            "listing_mic":ident["mic"],"observation_venue_mic":"IEXG","venue_code":"V",
            "requested_currency":"USD","response_currency":envelope.get("currency"),
            "identity_currency":ident["currency"],"conditions":list(row["c"]),
            "observation_at":row["t"],"received_at":receipt["received_at"],"market_date":ny.date().isoformat(),
            "session":"regular","source_url":url,"raw_sha256":receipt["sha256"],
            "identity_receipt_sha256":identity_receipt["sha256"],"identity_source_url":ident["source_url"],
            "entitlement_evidence_sha256":entitlement["evidence_sha256"],
            "observation":observation}
