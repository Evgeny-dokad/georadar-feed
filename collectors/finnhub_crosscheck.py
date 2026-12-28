"""DATA-02 Finnhub quote verification preview (no network, token, writer or scheduling)."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from urllib.parse import urlencode, urlsplit

from collectors.market_calendar import NY, regular_close, session

ENDPOINT = "https://finnhub.io/api/v1/quote"
MIC = {"XNAS", "XNYS", "XASE", "ARCX"}
MAX_AGE = 60  # local evidence policy, not provider entitlement
MAX_SKEW = 15
MAX_BPS = Decimal("50")
SYMBOL = re.compile(r"[A-Z0-9]+(?:[.-][A-Z0-9]+)*\Z")
IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,31}:[A-Za-z0-9][A-Za-z0-9_.-]{1,95}\Z")

def fail(reason):
    raise ValueError(reason)

def instant(v):
    if not isinstance(v, str):
        fail("missing timestamp")
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        fail("invalid timestamp")
    if d.tzinfo is None or d.utcoffset() is None:
        fail("missing timezone")
    return d.astimezone(timezone.utc)

def iso(d):
    return d.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

def price(v):
    if type(v) not in (float, int):
        fail("invalid price")
    try:
        n = Decimal(str(v))
    except InvalidOperation:
        fail("invalid price")
    if not n.is_finite() or not Decimal("0") < n <= Decimal("1000000000"):
        fail("invalid price")
    return n

def symbol(v):
    return isinstance(v, str) and len(v) <= 24 and SYMBOL.fullmatch(v)

def request_url(ticker):
    if not symbol(ticker):
        fail("invalid symbol")
    # A future authorized caller uses the credential only in X-Finnhub-Token
    # on this exact HTTPS endpoint, never in the URL, logs or result.
    return ENDPOINT + "?" + urlencode({"symbol":ticker})

def permit_request(recent_attempts, now, authorized_per_minute):
    """Advisory pure sliding-window gate. Single atomic caller must track
    attempted requests across all users of a credential; no I/O/rate reservation.
    """
    if type(authorized_per_minute) is not int or not 1 <= authorized_per_minute <= 60:
        return False
    if not isinstance(recent_attempts, (list, tuple)) or len(recent_attempts) > 10000:
        return False
    try:
        t = instant(now)
        starts = [instant(s) for s in recent_attempts]
    except ValueError:
        return False
    if any(s > t for s in starts):
        return False
    return (sum((t-s).total_seconds() <= 60 for s in starts) < authorized_per_minute
            and not any((t-s).total_seconds() <= 1 for s in starts))

def valid_listing(listing, ticker, obs):
    """Caller-supplied separately verified security passport, not inferred
    from Finnhub quote payload. No stable ID synthesis or ticker aliases.
    """
    if not isinstance(listing, dict) or listing.get("verified") is not True:
        fail("unverified listing")
    iid = listing.get("instrument_id")
    if not isinstance(iid, str) or not IDENT.fullmatch(iid) or iid.lower().startswith(("ticker:", "symbol:", "cik:")):
        fail("unverified instrument ID")
    if (listing.get("ticker") != ticker or listing.get("finnhub_symbol") != ticker
            or not isinstance(listing.get("mic"), str) or listing["mic"] not in MIC
            or listing.get("currency") != "USD" or listing.get("type") != "equity"):
        fail("listing conflict")
    observed = instant(listing.get("observed_at"))
    if observed > obs or observed.astimezone(NY).date() != obs.astimezone(NY).date():
        fail("listing not dated to observation")
    url = listing.get("source_url")
    if not isinstance(url, str) or len(url) > 500:
        fail("missing independent listing source")
    u = urlsplit(url)
    if (u.scheme != "https" or u.netloc not in {"www.sec.gov","www.nasdaq.com","www.nyse.com","www.nasdaqtrader.com"}
            or u.fragment or u.query or not u.path or u.path == "/"):
        fail("unsupported independent listing source")
    return iid

def no_duplicate_keys(pairs):
    data = {}
    for key,val in pairs:
        if key in data:
            fail("duplicate quote key")
        data[key] = val
    return data

def prior_day(obs):
    d = obs.astimezone(NY) - timedelta(days=1)
    # Existing bounded US cash calendar, not a weekday guess.
    for _ in range(14):
        if regular_close(d) is not None:
            return d.date().isoformat()
        d -= timedelta(days=1)
    fail("prior session unavailable")

def quote_preview(raw, envelope, listing, now, prior_close_evidence=None):
    """Caller-supplied raw response bytes and request/receipt evidence.
    No HTTP performed and no token handled; payload has no ticker, MIC or currency.
    """
    if not isinstance(envelope, dict) or envelope.get("http_status") != 200:
        fail("quote HTTP failure")
    ticker = envelope.get("requested_symbol")
    if not symbol(ticker) or envelope.get("request_url") != request_url(ticker) or envelope.get("response_url") != request_url(ticker):
        fail("unbound or redirected quote")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 16_384:
        fail("invalid quote body")
    data = json.loads(raw, object_pairs_hook=no_duplicate_keys)
    if not isinstance(data, dict) or "error" in data or not set(data) <= {"c","d","dp","h","l","o","pc","t"}:
        fail("unexpected quote response")
    if type(data.get("t")) is not int or not 0 < data["t"] < 4_102_444_800:
        fail("invalid quote observation seconds")
    observed = datetime.fromtimestamp(data["t"], timezone.utc)
    started, received, cutoff = instant(envelope.get("requested_at")), instant(envelope.get("received_at")), instant(now)
    if not started <= received <= cutoff or observed > received or (received-started).total_seconds() > 30:
        fail("inconsistent receipt clocks")
    age = (cutoff-observed).total_seconds()
    if age > MAX_AGE:
        fail("stale quote")
    iid = valid_listing(listing, ticker, observed)
    phase, ny = session(observed)
    current_phase, current_ny = session(cutoff)
    if phase != current_phase or ny.date() != current_ny.date() or phase == "closed":
        fail("session mismatch")
    c,o,h,l,pc = [price(data.get(k)) for k in ("c","o","h","l","pc")]
    if l > h or not l <= o <= h or phase == "regular" and not l <= c <= h:
        fail("invalid OHLC")
    # d/dp are only reported values; check if present without manufacturing.
    for key,expected in (("d",c-pc),("dp",(c-pc)/pc*100)):
        if key in data:
            v=data[key]
            if type(v) not in (float,int) or not Decimal(str(v)).is_finite() or abs(Decimal(str(v))-expected)>Decimal("0.02"):
                fail("reported change conflict")
    prior_date = None
    if prior_close_evidence is not None:
        p = prior_close_evidence
        if (not isinstance(p,dict) or p.get("verified") is not True
                or p.get("ticker") != ticker or p.get("instrument_id") != iid
                or p.get("mic") != listing["mic"] or p.get("currency") != listing["currency"]
                or p.get("basis") != "regular_close" or p.get("bar_date") != prior_day(observed)
                or p.get("source") not in {"exchange_close","independent_close"}
                or abs(price(p.get("price"))-pc)>Decimal("0.0001")):
            fail("prior close conflict")
        close_at = instant(p.get("source_at"))
        close_received = instant(p.get("received_at"))
        local = close_at.astimezone(NY)
        close_min = regular_close(local)
        if local.date().isoformat()!=p["bar_date"] or close_min is None or local.hour*60+local.minute!=close_min or local.second or local.microsecond or not close_at <= close_received <= received:
            fail("prior close clock conflict")
        prior_date=p["bar_date"]
    return {"schema":"georadar.finnhub-crosscheck-preview.v1","ticker":ticker,"instrument_id":iid,
            "currency":listing["currency"],"mic":listing["mic"],"type":"equity",
            "price":str(c),"provider_previous_close":str(pc),"prev_close_date":prior_date,
            "source_at":iso(observed),"source_at_kind":"provider_quote_timestamp",
            "received_at":iso(received),"source":"Finnhub /quote","source_url":request_url(ticker),
            "session":phase,"source_day":ny.date().isoformat(),"age_seconds":age,
            "listing_source":listing["source_url"],"listing_observed_at":listing["observed_at"],
            "response_sha256":hashlib.sha256(raw).hexdigest(),"live":False,
            "state":"freshness_checked_not_entitlement"}

def compare(raw, envelope, listing, primary, now):
    """Compare against a separately verified, timestamped source in the
    same regular session. No comparison with Yahoo daily aggregates.
    """
    def result(state):
        return {"state":state,"live":False}
    try:
        q = quote_preview(raw,envelope,listing,now)
        if not isinstance(primary,dict) or primary.get("verified") is not True or primary.get("source") not in {"independent_trade_feed","independent_quote_feed","exchange_trade_feed"}:
            return result("unverified_primary")
        if any(primary.get(k)!=q[k] for k in ("ticker","instrument_id","mic","currency","type")):
            return result("identity_conflict")
        if primary.get("source_at_kind") not in {"trade_timestamp","quote_timestamp"}:
            return result("not_comparable")
        obs, receipt, cutoff = instant(primary.get("source_at")), instant(primary.get("received_at")), instant(now)
        phase, ny = session(obs)
        ref = instant(q["source_at"])
        if (obs > receipt or receipt > cutoff or (cutoff-obs).total_seconds() > MAX_AGE
                or abs((obs-ref).total_seconds()) > MAX_SKEW or phase != "regular" or
                q["session"] != "regular" or primary.get("session") != phase or
                ny.date().isoformat() != q["source_day"]):
            return result("not_comparable")
        a,b=price(primary.get("price")),Decimal(q["price"])
        bps = abs(a-b)/a*10000
        return {"state":"within_tolerance" if bps<=MAX_BPS else "price_conflict",
                "difference_bps":str(bps.quantize(Decimal("0.01"))),
                "tolerance_bps":str(MAX_BPS),"live":False}
    except (ValueError, TypeError, InvalidOperation, OverflowError):
        return result("invalid_evidence")
