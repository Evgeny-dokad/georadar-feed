"""DATA-09 point-in-time issuer/listing association preview. No I/O or writes."""
import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo

SEC_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
NY = ZoneInfo("America/New_York")
# Explicit operating MICs, never execution venues. SEC generic exchange
# names cannot identify a different venue from Yahoo chart metadata.
SEC_MIC = {"Nasdaq": "XNAS", "NYSE": "XNYS", "NYSE American": "XASE", "NYSE Arca": "ARCX"}
YAHOO_MIC = {
    ("NMS", "NasdaqGS"): "XNAS", ("NGM", "NasdaqGM"): "XNAS",
    ("NCM", "NasdaqCM"): "XNAS", ("NYQ", "NYSE"): "XNYS",
    ("ASE", "NYSE American"): "XASE", ("PCX", "NYSEArca"): "ARCX",
}
QUOTE_EXCHANGE = {"XNAS":"NASDAQ","XNYS":"NYSE","XASE":"AMEX","ARCX":"NYSE ARCA"}
TICKER = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,23}\Z")

def instant(v):
    if not isinstance(v, str):
        raise ValueError("missing receipt")
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("invalid receipt") from None
    if d.tzinfo is None or d.utcoffset() is None:
        raise ValueError("missing timezone")
    return d

def no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate JSON key")
        out[k] = v
    return out

def parse_snapshot(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 5_000_000:
        raise ValueError("invalid SEC snapshot size")
    obj = json.loads(raw, object_pairs_hook=no_duplicates)
    if not isinstance(obj, dict) or set(obj) != {"fields", "data"}:
        raise ValueError("unexpected SEC snapshot")
    fields = obj["fields"]
    if not isinstance(fields, list) or len(fields) != 4 or set(fields) != {"cik", "name", "ticker", "exchange"}:
        raise ValueError("invalid SEC columns")
    data = obj["data"]
    if not isinstance(data, list) or not 0 < len(data) <= 50_000:
        raise ValueError("invalid SEC row count")
    out = {}
    for row in data:
        if not isinstance(row, list) or len(row) != len(fields):
            raise ValueError("malformed SEC row")
        r = dict(zip(fields, row))
        t = r["ticker"]
        if not isinstance(t, str) or not TICKER.fullmatch(t):
            continue  # no punctuation alias inference
        cik = r["cik"]
        cik = str(cik) if type(cik) is int else cik
        cik = cik.zfill(10) if isinstance(cik, str) and re.fullmatch(r"[0-9]{1,10}", cik) and int(cik) > 0 else None
        mic = SEC_MIC.get(r["exchange"]) if isinstance(r["exchange"], str) else None
        # Invalid or unsupported rows for an otherwise exact ticker are
        # retained as conflict evidence rather than silently deleted.
        out.setdefault(t, set()).add((cik, mic))
    return out

def preview(raw, sec_url, sec_received_at, quotes, now):
    """Read-only snapshot candidates; caller must acquire actual SEC bytes.
    No stable instrument_id, verified alias, historical validity or writing.
    """
    if sec_url != SEC_URL:
        raise ValueError("unsupported SEC source")
    receipt, cutoff = instant(sec_received_at), instant(now)
    if receipt > cutoff or receipt.astimezone(NY).date() != cutoff.astimezone(NY).date():
        raise ValueError("SEC snapshot not same-day or future")
    by_ticker = parse_snapshot(raw)
    if not isinstance(quotes, dict) or len(quotes) > 20_000 or any(not isinstance(t, str) for t in quotes):
        raise ValueError("invalid quotes")
    rows, skipped = [], {}
    for t, q in sorted(quotes.items()):
        def reject(reason):
            skipped[reason] = skipped.get(reason, 0) + 1
        if not isinstance(t, str) or not TICKER.fullmatch(t) or not isinstance(q, dict) or q.get("t") != t:
            reject("ticker"); continue
        if q.get("kind") != "current" or any(k in q for k in ("retained", "retained_reason", "retained_kind")):
            reject("not-current"); continue
        try:
            qtime = instant(q.get("received_at"))
        except ValueError:
            reject("receipt"); continue
        day = qtime.astimezone(NY).date().isoformat()
        if qtime > cutoff or day != receipt.astimezone(NY).date().isoformat() or q.get("bar_date") != day or q.get("source_at") != day or q.get("source_at_kind") != "bar_date":
            reject("receipt"); continue
        meta, ident = q.get("source_identity"), q.get("identity")
        if not isinstance(meta, dict) or not isinstance(ident, dict):
            reject("missing-listing"); continue
        expected = YAHOO_MIC.get((meta.get("exchangeName"), meta.get("fullExchangeName"))) if all(isinstance(meta.get(k), str) for k in ("exchangeName", "fullExchangeName")) else None
        if not expected or meta.get("kind") != "yahoo_chart_listing" or meta.get("symbol") != t or meta.get("currency") != "USD" or meta.get("exchangeTimezoneName") != "America/New_York" or meta.get("instrumentType") != "EQUITY":
            reject("unsupported-listing"); continue
        if q.get("mic") != expected or q.get("exchange") != QUOTE_EXCHANGE[expected] or q.get("currency") != "USD" or q.get("src") != "Yahoo Finance (batch, delayed)" or q.get("url") != "https://finance.yahoo.com/quote/" + t or any(ident.get(k) != v for k,v in {"ticker":t,"currency":"USD","mic":expected,"src":q.get("src"),"url":q.get("url"),"as_of":day}.items()) or ident.get("verified") is not True:
            reject("listing-conflict"); continue
        hits = by_ticker.get(t, set())
        if not hits:
            reject("missing-cik"); continue
        if len(hits) != 1:
            reject("ambiguous-sec"); continue
        cik, mic = next(iter(hits))
        if not cik or mic != expected:
            reject("sec-listing-conflict"); continue
        rows.append({"ticker":t, "mic":mic, "exchange":mic, "cik":cik,
                     "type":"equity", "as_of":day, "state":"candidate_only",
                     "sec_received_at":sec_received_at,"quote_received_at":q["received_at"],
                     "sec_source":SEC_URL,"quote_source":q["url"]})
    return {"schema":"georadar.instrument-association-preview.v1",
            "sec_sha256":hashlib.sha256(raw).hexdigest(),
            "rows":rows,"skipped":skipped}
