"""DATA-05 disabled operator SEC transport. No import-time network, CLI, schedule,
filesystem, DB, secrets, or publication. Explicit trusted operator only.
The caller attests a genuine contact; syntax checks cannot authenticate it.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from http.client import HTTPException
import re
import ssl
import threading
import time
import weakref
from urllib.error import HTTPError, URLError
from urllib.request import (
    build_opener, HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request,
)
from . import sec_companyfacts as facts
from . import sec_ownership_xml as ownership

HEADER_LIMIT = 256 * 1024
TIMEOUT = 15
BODY_DEADLINE = 45
# Process-wide serialized starts, at most one request per second. No retry.
# The authorized operator must coordinate any *other* processes/IP users.
_LOCK = threading.Lock()
_LAST_START = None
_OWNERSHIP_FORMS = {"4", "4/A", "13F-HR", "13F-HR/A"}
_CURRENT_REPORT_FORMS = {"8-K", "8-K/A"}
_XML_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\.xml", re.I)
_TYPES = {
    "json": {"application/json"},
    "header": {"text/html"},
    "xml": {"text/xml", "application/xml"},
}
_LIMITS = {"json": facts.MAX, "header": HEADER_LIMIT, "xml": ownership.MAX_XML}


class SecTransportError(ValueError):
    """Sanitized stable error; never includes request header/contact or body."""


def _fail(code):
    raise SecTransportError(code) from None


def _user_agent(identity, contact, confirmed):
    if confirmed is not True or not isinstance(identity, str) or not 2 <= len(identity) <= 100 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,_()/-]*", identity) or identity != identity.strip():
        _fail("genuine-contact-required")
    if not isinstance(contact, str) or len(contact) > 254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", contact):
        _fail("genuine-contact-required")
    local, domain = contact.rsplit("@", 1)
    domain = domain.lower()
    if len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in local or any(not k or k.startswith("-") or k.endswith("-") for k in domain.split(".")) or domain.split(".")[-1] in {"invalid", "example", "test", "localhost"} or any(domain == d or domain.endswith("." + d) for d in ("example.com", "example.net", "example.org")):
        _fail("genuine-contact-required")
    # Runtime in-memory header only; no default, logging, or persisted contact.
    return identity + " " + contact


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Refuse before issuing a second request. No same-host exceptions.
        # urllib has not entered our response context on this path.
        if fp is not None:
            fp.close()
        _fail("redirect")


def _opener():
    return build_opener(ProxyHandler({}), _NoRedirect(),
                        HTTPSHandler(context=ssl.create_default_context()))


def _stamp():
    # Whole milliseconds match the terminal header adapter; receipt is
    # captured after complete response read, not filing/publication time.
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _now():
    return datetime.now(timezone.utc)


def _header(headers, name):
    values = headers.get_all(name, [])
    if len(values) > 1:
        _fail("duplicate-response-header")
    return values[0].strip() if values else None


def _select(cik, accession, form, allowed):
    cik = facts.norm_cik(cik)
    if not isinstance(accession, str) or not facts.ACCESSION.fullmatch(accession) or not isinstance(form, str) or form not in allowed:
        _fail("invalid-filing-selector")
    return cik


def _folder(cik, accession):
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"


def _filename(name):
    if not isinstance(name, str) or not _XML_NAME.fullmatch(name) or ".." in name:
        _fail("invalid-xml-filename")
    return name


@dataclass(frozen=True, eq=False)
class Receipt:
    url: str
    received_at: str
    sha256: str
    content_type: str
    size: int
    _raw: bytes = field(repr=False)
    _issuer: object = field(repr=False)

    def metadata(self):
        return {"url": self.url, "received_at": self.received_at,
                "sha256": self.sha256, "content_type": self.content_type,
                "size": self.size}

    def header_adapter_input(self):
        # Only header receipt, raw in memory for the existing exact parser.
        # Do not print this input: official headers may include identities.
        if not self.url.endswith("-index-headers.html") or self.content_type != "text/html":
            _fail("header-receipt-required")
        try:
            txt = self._raw.decode("utf-8-sig", errors="strict")
        except UnicodeError:
            _fail("header-encoding")
        return {"url": self.url, "requested_url": self.url,
                "retrieved_at": self.received_at, "header_text": txt}


class SecClient:
    """Only public CIK/accession/form selectors; caller explicitly opts in.

    No arbitrary URL or user-controlled request headers accepted by public
    methods. To use Form 4/13F, caller first fetches header, runs the existing
    terminal SGML adapter on the returned in-memory input, then supplies that
    normalized row with the same receipt. Row correctness remains caller /
    adapter trust, not cryptographic authentication.
    """
    def __init__(self, *, identity, contact, genuine_contact_confirmed):
        self._agent = _user_agent(identity, contact, genuine_contact_confirmed)
        self._opener = _opener()
        self._issuer = object()
        self._receipts = weakref.WeakSet()

    def _fetch(self, url, kind):
        global _LAST_START
        limit = _LIMITS[kind]
        # Validate even the private entrypoint before constructing request.
        if kind == "json":
            safe = re.fullmatch(r"https://data\.sec\.gov/(?:api/xbrl/companyfacts|submissions)/CIK\d{10}\.json", url)
        else:
            m = re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/([1-9]\d{0,9})/(\d{18})/([A-Za-z0-9_.-]+)", url)
            safe = m and ((kind == "header" and m[3] == m[2][:10] + "-" + m[2][10:12] + "-" + m[2][12:] + "-index-headers.html") or
                            (kind == "xml" and _XML_NAME.fullmatch(m[3]) and ".." not in m[3]))
        if not safe:
            _fail("unsafe-request-url")
        request = Request(url, method="GET", headers={
            "User-Agent": self._agent, "Accept": ", ".join(sorted(_TYPES[kind])),
            "Accept-Encoding": "identity",
        })
        with _LOCK:
            # Lock includes body lifetime; same-process instances cannot burst.
            if _LAST_START is not None:
                delay = 1.0 - (time.monotonic() - _LAST_START)
                if delay > 0:
                    time.sleep(delay)
            _LAST_START = time.monotonic()
            try:
                with self._opener.open(request, timeout=TIMEOUT) as response:
                    if response.status != 200:
                        _fail("http-status")
                    if response.geturl() != url:
                        _fail("redirect")
                    encoding = _header(response.headers, "Content-Encoding")
                    if encoding is not None and encoding.lower() != "identity":
                        _fail("unsupported-content-encoding")
                    ct = _header(response.headers, "Content-Type")
                    mime = ct.split(";", 1)[0].strip().lower() if ct else ""
                    if mime not in _TYPES[kind] or ct and ";" in ct and not re.fullmatch(r"\s*charset\s*=\s*(?:utf-8|utf8|\"utf-8\"|\"utf8\")\s*",ct.split(";",1)[1],re.I):
                        _fail("unexpected-content-type")
                    length = _header(response.headers, "Content-Length")
                    if length is not None and (not re.fullmatch(r"[0-9]{1,12}", length) or not 0 < int(length) <= limit):
                        _fail("response-size")
                    chunks, total = [], 0
                    while True:
                        if time.monotonic() - _LAST_START > BODY_DEADLINE:
                            _fail("response-deadline")
                        chunk = response.read(min(65536, limit + 1 - total))
                        if time.monotonic() - _LAST_START > BODY_DEADLINE:
                            _fail("response-deadline")
                        if not chunk:
                            break
                        if not isinstance(chunk, bytes):
                            _fail("response-type")
                        total += len(chunk)
                        if total > limit:
                            _fail("response-size")
                        chunks.append(chunk)
                    if total == 0 or length is not None and total != int(length):
                        _fail("response-size")
                    raw = b"".join(chunks)
                    received = _stamp()
            except SecTransportError:
                raise
            except HTTPError as exc:
                code = exc.code
                exc.close()
                # No retry on 429, 403, 5xx, or any other error.
                _fail("http-" + str(code) if isinstance(code, int) and 100 <= code <= 599 else "http-error")
            except (URLError, OSError, TimeoutError, ValueError, HTTPException):
                _fail("transport")
        receipt = Receipt(url, received, hashlib.sha256(raw).hexdigest(), mime, total, raw, self._issuer)
        self._receipts.add(receipt)
        return receipt

    def preview_companyfacts(self, *, cik, accession, form, taxonomy, concept, unit):
        cik = _select(cik, accession, form, facts.FORMS)
        # Reuse exact selection bounds before contact; parser verifies all rows.
        if not isinstance(taxonomy, str) or taxonomy not in {"us-gaap", "ifrs-full", "dei"} or not isinstance(concept, str) or not facts.TAG.fullmatch(concept) or not isinstance(unit, str) or not facts.UNIT.fullmatch(unit):
            _fail("invalid-fact-selector")
        c = self._fetch(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json", "json")
        s = self._fetch(f"https://data.sec.gov/submissions/CIK{cik}.json", "json")
        result = facts.normalize(c._raw, s._raw, cik=cik, taxonomy=taxonomy, concept=concept, unit=unit, accession=accession,
                                 company_url=c.url, submissions_url=s.url, company_received_at=c.received_at,
                                 submissions_received_at=s.received_at, now=_now())
        if any(r["form"] != form for r in result["rows"]):
            _fail("selected-form-mismatch")
        # Explicit selected concept only, never raw response or other issuers.
        return {**result, "transport_preview": True,
                "transport_receipts": [c.metadata(), s.metadata()]}

    def fetch_ownership_header(self, *, cik, accession, form):
        cik = _select(cik, accession, form, _OWNERSHIP_FORMS)
        return self._fetch(_folder(cik, accession) + accession + "-index-headers.html", "header")

    def _ownership_header(self, *, cik, accession, form, receipt, normalized, allowed, role):
        cik = _select(cik, accession, form, allowed)
        folder = _folder(cik, accession)
        if not isinstance(receipt, Receipt) or receipt._issuer is not self._issuer or receipt not in self._receipts or receipt.url != folder + accession + "-index-headers.html" or receipt.content_type != "text/html" or receipt.sha256 != hashlib.sha256(receipt._raw).hexdigest() or receipt.size != len(receipt._raw):
            _fail("header-receipt-required")
        # Verify the exact same receipt is referenced; the caller is still
        # responsible for actually using the terminal parser on these bytes.
        if not isinstance(normalized, dict) or not isinstance(normalized.get("sec_meta"), dict) or normalized.get("url") != receipt.url or normalized["sec_meta"].get("retrieved_at") != receipt.received_at:
            _fail("header-receipt-mismatch")
        ncik, nacc, nform, _, _, nf = ownership.filing(normalized, allowed, role, _now())
        if (ncik, nacc, nform, nf) != (cik, accession, form, folder):
            _fail("header-selector-mismatch")
        return folder

    def fetch_8k_header(self, *, cik, accession, form):
        """Exact public current-report index-header only; not the report body."""
        cik = _select(cik, accession, form, _CURRENT_REPORT_FORMS)
        return self._fetch(_folder(cik, accession) + accession + "-index-headers.html", "header")

    def preview_8k_header(self, *, cik, accession, form, header_receipt, normalized_header):
        """Same receipt + existing SEC SGML parser output; no additional fetch.

        This validates the filing-header identity and dates, not the 8-K
        document content, materiality, price impact or source authentication.
        """
        self._ownership_header(cik=cik, accession=accession, form=form, receipt=header_receipt,
            normalized=normalized_header, allowed=_CURRENT_REPORT_FORMS, role="filer")
        meta = normalized_header["sec_meta"]
        return {"schema": "georadar.sec.8k.filing-header.v1", "transport_preview": True,
                "accession": normalized_header["accession"], "form": normalized_header["form"],
                "filer_cik": facts.norm_cik(normalized_header["cik"]),
                "report_period": meta["report_period"], "filing_date": meta["filing_date"],
                "actual_publication_timestamp": None, "amendment": meta["amendment"], "amends_accession": None,
                "coverage_complete": False, "transport_receipts": [header_receipt.metadata()]}

    def preview_form4(self, *, cik, accession, form, header_receipt, normalized_header, xml_filename):
        name = _filename(xml_filename)
        folder = self._ownership_header(cik=cik, accession=accession, form=form, receipt=header_receipt,
             normalized=normalized_header, allowed={"4", "4/A"}, role="issuer")
        x = self._fetch(folder + name, "xml")
        result = ownership.normalize_form4(normalized_header, x._raw, url=x.url, received_at=x.received_at, now=_now())
        # Aggregate only: no owner identifiers or transaction/price rows.
        return {"schema": result["schema"], "transport_preview": True, "accession": accession, "form": form,
                "issuer_cik": result["issuer_cik"], "report_period": result["report_period"], "filing_date": result["filing_date"],
                "coverage_complete": False, "supported_transaction_count": len(result["transactions"]),
                "derivative_transactions_omitted": result["derivative_transactions_omitted"],
                "transport_receipts": [header_receipt.metadata(), x.metadata()]}

    def preview_13f(self, *, cik, accession, form, header_receipt, normalized_header, cover_filename, table_filename):
        cover, table = _filename(cover_filename), _filename(table_filename)
        if cover.lower() == table.lower():
            _fail("duplicate-document")
        folder = self._ownership_header(cik=cik, accession=accession, form=form, receipt=header_receipt,
             normalized=normalized_header, allowed={"13F-HR", "13F-HR/A"}, role="filer")
        c = self._fetch(folder + cover, "xml")
        t = self._fetch(folder + table, "xml")
        result = ownership.normalize_13f(normalized_header, c._raw, t._raw, cover_url=c.url, table_url=t.url,
                                         cover_received_at=c.received_at, table_received_at=t.received_at, now=_now())
        return {"schema": result["schema"], "transport_preview": True, "accession": accession, "form": form,
                "filer_cik": result["filer_cik"], "report_period": result["report_period"], "filing_date": result["filing_date"],
                "coverage_complete": False, "reported_entry_count": len(result["holdings"]),
                "transport_receipts": [header_receipt.metadata(), c.metadata(), t.metadata()]}
