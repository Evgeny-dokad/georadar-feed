"""DATA-05: offline SEC Company Facts to filing-bound evidence. No network or writes."""
import json, re, hashlib
from datetime import date, datetime, timezone
from decimal import Decimal

MAX = 32 * 1024 * 1024
FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A", "20-F", "20-F/A", "40-F", "40-F/A", "6-K", "6-K/A"}
ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
TAG = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,159}")
UNIT = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:/[A-Za-z][A-Za-z0-9]*)?")

def fail(msg):
    raise ValueError(msg)

def unique(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            fail("duplicate JSON key")
        out[k] = v
    return out

def raw_data(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX:
        fail("invalid JSON byte size")
    def bad_constant(_):
        fail("invalid number")
    try:
        doc = json.loads(raw, object_pairs_hook=unique, parse_float=Decimal, parse_int=int, parse_constant=bad_constant)
    except (UnicodeError, RecursionError, OverflowError, TypeError):
        fail("invalid JSON")
    if not isinstance(doc, dict):
        fail("invalid JSON object")
    return doc

def day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        fail("invalid date")
    return date.fromisoformat(value)

def instant(s, now):
    if not isinstance(s, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", s):
        fail("invalid receipt")
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if not isinstance(now, datetime) or now.utcoffset() is None or d > now:
        fail("future receipt")
    return d

def norm_cik(v):
    if type(v) is int:
        v = str(v)
    if not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,10}", v) or int(v) <= 0:
        fail("invalid CIK")
    return v.zfill(10)

def source(raw, url, received_at, expected, now):
    if url != expected:
        fail("unexpected SEC response URL")
    at = instant(received_at, now)
    return raw_data(raw), at, hashlib.sha256(raw).hexdigest()

def numeric(value):
    if type(value) not in (int, Decimal):
        fail("nonnumeric XBRL value")
    d = Decimal(value)
    # Keep exact coefficient, never coerce to IEEE floats or scale units.
    if not d.is_finite() or len(d.as_tuple().digits) > 100 or abs(d.as_tuple().exponent) > 100:
        fail("out-of-bounds numeric")
    return format(d, "f")

def normalize(company_raw, submissions_raw, *, cik, taxonomy, concept, unit, accession,
              company_url, submissions_url, company_received_at, submissions_received_at, now):
    """One explicit accession/concept/unit; atomic rejection of invalid or conflicting selected facts.
    Missing accession mapping (older submissions pages) fails closed. Other filings are out of scope.
    """
    cik = norm_cik(cik)
    if not isinstance(accession, str) or not ACCESSION.fullmatch(accession) or not isinstance(taxonomy, str) or taxonomy not in {"us-gaap", "ifrs-full", "dei"} or not isinstance(concept, str) or not TAG.fullmatch(concept) or not isinstance(unit, str) or not UNIT.fullmatch(unit):
        fail("invalid selector")
    company, ct, chash = source(company_raw, company_url, company_received_at,
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", now)
    subs, st, shash = source(submissions_raw, submissions_url, submissions_received_at,
        f"https://data.sec.gov/submissions/CIK{cik}.json", now)
    if norm_cik(company.get("cik")) != cik or norm_cik(subs.get("cik")) != cik:
        fail("issuer CIK mismatch")
    filing_obj = subs.get("filings")
    recent = filing_obj.get("recent") if isinstance(filing_obj, dict) else None
    if not isinstance(recent, dict):
        fail("invalid recent filings")
    names = ("accessionNumber", "filingDate", "reportDate", "form")
    arrays = [recent.get(k) for k in names]
    if any(not isinstance(a, list) for a in arrays) or len({len(a) for a in arrays}) != 1 or len(arrays[0]) > 100_000:
        fail("invalid recent filing columns")
    filings = {}
    # Unrelated non-XBRL forms and their empty report dates are not admitted.
    for acc, filed, report, form in zip(*arrays):
        if acc != accession:
            continue
        if not isinstance(form, str) or form not in FORMS:
            fail("unsupported selected filing form")
        if not isinstance(acc, str) or not ACCESSION.fullmatch(acc) or acc in filings:
            fail("invalid or duplicate accession")
        fd, rd = day(filed), day(report)
        if rd > fd or fd > st.date():
            fail("invalid filing dates")
        filings[acc] = (fd, rd, form)
    try:
        facts = company["facts"][taxonomy][concept]["units"][unit]
    except (KeyError, TypeError):
        fail("missing exact fact selector")
    if not isinstance(facts, list) or not facts or len(facts) > 100_000:
        fail("no admissible facts")
    seen = {}
    for f in facts:
        if not isinstance(f, dict):
            fail("invalid fact")
        acc = f.get("accn")
        if acc != accession:
            continue
        if acc not in filings:
            fail("unmatched fact accession")
        fd, rd, form = filings[acc]
        if f.get("form") != form or day(f.get("filed")) != fd or fd > ct.date():
            fail("fact/filing provenance mismatch")
        end = day(f.get("end"))
        start = day(f["start"]) if "start" in f else None
        if end > rd or (start is not None and start > end):
            fail("invalid observation period")
        val = numeric(f.get("val"))
        key = (acc, start.isoformat() if start else "", end.isoformat())
        row = {"issuer_cik": cik, "accession": acc, "form": form, "amendment": form.endswith("/A"),
               "amends_accession": None, "taxonomy": taxonomy, "concept": concept, "unit": unit, "value_decimal": val,
               "observation_start": start.isoformat() if start else None, "observation_end": end.isoformat(),
               "filing_report_period": rd.isoformat(), "filing_date": fd.isoformat(),
               "actual_publication_timestamp": None, "acceptance_timestamp": None,
               "publication_basis": "SEC filing date, not publication instant", "ticker": None}
        if key in seen and Decimal(seen[key]["value_decimal"]) != Decimal(val):
            fail("conflicting duplicate fact")
        if key not in seen:
            seen[key] = row
    if not seen:
        fail("no facts for selected accession")
    return {"schema": "georadar.sec.xbrl.filing-bound.v1", "scope": "selected accession/concept/unit, recent filings only",
            "coverage_complete": False, "source": "SEC EDGAR", "issuer_cik": cik,
            "companyfacts_receipt": {"url": company_url, "received_at": company_received_at, "sha256": chash},
            "submissions_receipt": {"url": submissions_url, "received_at": submissions_received_at, "sha256": shash},
            "rows": [seen[k] for k in sorted(seen)]}
