"""DATA-10 read-only civilian award -> issuer linkage and display preview.

Only explicit independently attested direct legal identity can set a ticker.
No network, credential, name matching, parent attribution or database write.
"""
import datetime as dt
import hashlib
import json
import re
from urllib.parse import urlsplit

if __package__:
    from .usaspending_award_detail import preview_detail, clock, pairs, invalid
else:
    from usaspending_award_detail import preview_detail, clock, pairs, invalid

HEX = re.compile(r"[0-9a-f]{64}\Z")
CIK = re.compile(r"[0-9]{10}\Z")
TICKER = re.compile(r"[A-Z][A-Z0-9-]{0,11}\Z")
EXCHANGES = {"NYSE", "Nasdaq", "NYSE American", "NYSE Arca"}
MAX_PROOF = 4 * 1024 * 1024


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def day(s):
    need(isinstance(s, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", s), "invalid identity date")
    return dt.date.fromisoformat(s)


def uri(value, host):
    need(isinstance(value, str), "invalid proof URL")
    u = urlsplit(value)
    need(u.scheme == "https" and u.netloc == host and not u.query and not u.fragment
         and "%" not in u.path and "\\" not in u.path and ".." not in u.path.split("/"), "invalid proof URL")
    return u.path


def proof_bytes(raw, receipt, now):
    need(isinstance(raw, bytes) and 0 < len(raw) <= MAX_PROOF and isinstance(receipt, dict), "proof bytes")
    sha = hashlib.sha256(raw).hexdigest()
    need(isinstance(receipt.get("sha256"), str) and HEX.fullmatch(receipt["sha256"])
         and sha == receipt["sha256"], "proof digest mismatch")
    at = clock(receipt.get("received_at"))
    need(at <= now, "future proof receipt")
    return sha, at


def token(raw, ascii_value):
    return re.search(rb"(?<![A-Za-z0-9])" + ascii_value.encode("ascii") + rb"(?![A-Za-z0-9])", raw) is not None


def exact_issuer_link(award, *, link, identity_raw, listing, listing_raw, now):
    """Check independently verified linkage and raw-receipt consistency.

    Text tokens alone never establish a relationship: an authorized reviewer
    must explicitly attest the exact direct legal entity and dated continuity.
    SEC source authenticity and that legal determination are external gates.
    """
    need(isinstance(link, dict) and isinstance(listing, dict), "missing independent issuer proof")
    need(all(d.get("_demo") is not True and d.get("_synthetic") is not True for d in (link, listing)),
         "synthetic linkage evidence")
    uei = award["recipient_uei_reported"]
    signed = award["signed_date"]
    need(uei is not None and signed is not None, "award recipient identifier or date missing")
    cik = link.get("issuer_cik")
    need(isinstance(cik, str) and CIK.fullmatch(cik) and int(cik) > 0, "invalid issuer CIK")
    need(link.get("kind") == "explicit_uei_cik_same_legal_entity"
         and link.get("verified") is True and link.get("relationship") == "prime_award_recipient_is_issuer_legal_entity"
         and link.get("recipient_uei") == uei and link.get("award_key") == award["generated_award_id"]
         and link.get("award_raw_sha256") == award["raw_sha256"]
         and link.get("signed_date") == signed, "recipient scope or provenance mismatch")
    # A filing under the issuer's accession is required, not a third-party
    # company-name match, parent CIK or another entity's filing.
    path = uri(link.get("url"), "www.sec.gov")
    prefix = "/Archives/edgar/data/" + str(int(cik)) + "/"
    need(path.startswith(prefix) and re.fullmatch(r"[0-9]{18}/[A-Za-z0-9_.-]+", path[len(prefix):]), "wrong issuer filing URL")
    identity_sha, identity_at = proof_bytes(identity_raw, link, now)
    need(identity_sha != award["raw_sha256"] and token(identity_raw, uei) and token(identity_raw, cik),
         "missing explicit UEI/CIK tokens in independent evidence")
    # SEC submissions hold current issuer ticker/exchanges. Require exactly
    # one, never choose a class by string similarity or use a parent ticker.
    listing_path = uri(listing.get("url"), "data.sec.gov")
    need(listing_path == "/submissions/CIK" + cik + ".json", "wrong SEC listing URL")
    list_sha, list_at = proof_bytes(listing_raw, listing, now)
    need(list_sha not in {identity_sha, award["raw_sha256"]}, "non-independent listing receipt")
    doc = json.loads(listing_raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    need(isinstance(doc, dict) and doc.get("_demo") is not True and doc.get("_synthetic") is not True, "invalid or synthetic SEC listing")
    actual = doc.get("cik")
    need(type(actual) is int or isinstance(actual, str) and re.fullmatch(r"[0-9]{1,10}", actual), "invalid listing CIK")
    need(0 < int(actual) <= 9999999999 and str(actual).zfill(10) == cik, "listing issuer mismatch")
    tickers, exchanges = doc.get("tickers"), doc.get("exchanges")
    need(isinstance(tickers, list) and isinstance(exchanges, list)
         and len(tickers) == len(exchanges) == 1, "ambiguous or absent issuer listing")
    ticker, exchange = tickers[0], exchanges[0]
    need(isinstance(ticker, str) and TICKER.fullmatch(ticker) and isinstance(exchange, str)
         and exchange in EXCHANGES and listing.get("ticker") == ticker, "unsupported or mismatched listing")
    # Award can predate today's issuer organization; prove legal entity
    # continuity across the award signature and current listing receipt, not
    # that today's ticker was actually trading on the historical date.
    valid_from = day(link.get("identity_valid_from"))
    valid_to = day(link.get("identity_valid_to"))
    listed_on = list_at.astimezone(dt.timezone.utc).date()
    need(valid_from <= day(signed) <= listed_on <= valid_to <= identity_at.astimezone(dt.timezone.utc).date(),
         "identity continuity does not cover award and listing receipt")
    return {"issuer_attribution_verified": True, "ticker": ticker, "issuer_cik": cik,
            "listing_exchange_reported": exchange, "listing_received_at": listing["received_at"],
            "identity_valid_from": valid_from.isoformat(), "identity_valid_to": valid_to.isoformat(),
            "identity_source_url": link["url"], "identity_source_sha256": identity_sha,
            "identity_received_at": link["received_at"], "listing_source_url": listing["url"],
            "listing_source_sha256": list_sha,
            "ticker_scope": "current unique SEC listing at receipt, not historical ticker"}


def display_preview(award, attribution):
    amounts = award["source_amounts"]
    def value(key):
        return (amounts[key] + " USD") if amounts[key] is not None else "не раскрыто"
    amount = ("Текущий объём контракта: " + value("base_exercised_options") +
              "; потенциальный объём: " + value("base_and_all_options") +
              "; обязательства: " + value("total_obligation") +
              "; накопленные расходы (outlay): " + value("total_outlay"))
    period = award["period_of_performance_reported"] or {}
    def shown(key):
        return period.get(key)[:10] if period.get(key) is not None else "не указано"
    detail = ("Получатель основного контракта: " + award["recipient_name_reported"] +
              "; UEI: " + (award["recipient_uei_reported"] or "не указан") +
              ". Период: " + shown("start_date") + " — " + shown("end_date") +
              "; потенциальный конец: " + shown("potential_end_date") +
              ". Суммы накопленные, не отдельный платёж или изменение обязательств. Публикация не установлена. ")
    detail += ("Тикер по текущей записи SEC, не исторический." if attribution["ticker"] else
               "Связь получателя с публичным эмитентом не установлена.")
    # Existing terminal uses t/title/at/stage/agency/amount/detail/src/url,
    # with separate passport event/publication/receipt. No verified claim or
    # severity asserted; even a linked ticker is only issuer identity proof.
    out = {"event_id": award["generated_award_id"], "t": attribution["ticker"] or "",
           "title": "Контракт NARA " + award["award_id"], "stage": "award",
           "agency": "National Archives and Records Administration",
           "amount": amount, "detail": detail, "src": "USAspending award detail",
           "url": award["url"], "at": award["signed_date"], "event_at": award["signed_date"],
           "published_at": None, "retrieved_at": award["received_at"],
           "received_at": award["received_at"], "status": "fact", "verified": False,
           "source_amounts": dict(amounts), "currency": "USD",
           "period_of_performance_reported": dict(period) if period else None,
           "award_key": award["generated_award_id"], "recipient_scope": "prime_award_recipient",
           "issuer_attribution_verified": attribution["issuer_attribution_verified"],
           "issuer_attribution": dict(attribution), "write_authorized": False}
    if award["signed_date"] is not None:
        out["event_status"] = "occurred"  # signature occurred; no claim contract is active/completed
    if attribution["ticker"]:
        out["issuer_cik"] = attribution["issuer_cik"]
        out["ticker_scope"] = attribution["ticker_scope"]
    return out


def preview_link(raw, *, endpoint, expected_award_id, received_at, now,
                 link=None, identity_raw=None, listing=None, listing_raw=None):
    # Always use the exact civilian-only parser on raw bytes. Never accept
    # an arbitrary caller-constructed award object as an authenticated pilot.
    award = preview_detail(raw, endpoint=endpoint, expected_award_id=expected_award_id,
                           received_at=received_at, now=now)
    attribution = {"issuer_attribution_verified": False, "ticker": None, "issuer_cik": None}
    if any(x is not None for x in (link, identity_raw, listing, listing_raw)):
        attribution = exact_issuer_link(award, link=link, identity_raw=identity_raw,
                                        listing=listing, listing_raw=listing_raw, now=clock(now))
    return {"award": award, "attribution": attribution,
            "contract_preview": display_preview(award, attribution), "write_authorized": False}
