"""DATA-05: disabled, bounded SEC Form 4 and 13F XML preview; no network/writes."""
import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal
from .sec_companyfacts import ACCESSION, day, instant, norm_cik, fail

MAX_XML = 16 * 1024 * 1024
F13 = "http://www.sec.gov/edgar/thirteenffiler"
TABLE = "http://www.sec.gov/edgar/document/thirteenf/informationtable"

def parse_xml(raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_XML:
        fail("invalid XML size")
    try:
        # Accept only UTF-8; DTD/entity declarations, NUL and external
        # processing instructions are refused before parsing.
        txt = raw.decode("utf-8-sig")
        if "\x00" in txt or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", txt, re.I):
            fail("prohibited XML declaration")
        if re.search(r"<\?(?!xml(?:\s|\?))", txt, re.I):
            fail("prohibited XML processing instruction")
        root = ET.fromstring(txt)
    except (UnicodeError, ET.ParseError, RecursionError):
        fail("invalid XML")
    count = 0
    stack = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        count += 1
        if depth > 24 or count > 500_000:
            fail("XML complexity limit")
        stack.extend((c, depth+1) for c in node)
    return root

def path(node, parts, ns="", optional=False):
    for i, part in enumerate(parts.split("/")):
        tag = f"{{{ns}}}{part}" if ns else part
        matches = [x for x in node if x.tag == tag]
        if not matches and optional and i == len(parts.split("/"))-1:
            return None
        if len(matches) != 1:
            fail("missing or duplicate XML element: " + part)
        node = matches[0]
    return node

def val(node, parts, ns="", optional=False):
    n = path(node, parts, ns, optional=optional)
    if n is None:
        return None
    if len(n) or not n.text or not n.text.strip() or len(n.text) > 500:
        fail("invalid XML scalar")
    return n.text.strip()

def numeric(s, *, integer=False):
    if not isinstance(s, str) or not re.fullmatch(r"[0-9]{1,30}" if integer else r"[0-9]{1,30}(?:\.[0-9]{1,20})?", s):
        fail("invalid nonnegative numeric XML value")
    return int(s) if integer else format(Decimal(s), "f")

def filing(header, allowed, role, now):
    # Contract from the existing terminal normalizeSecHeader. This validates
    # the supplied header shape; it is not cryptographic authentication.
    if not isinstance(header, dict) or not isinstance(header.get("sec_meta"), dict):
        fail("invalid header evidence")
    meta = header["sec_meta"]
    cik = norm_cik(header.get("cik"))
    acc = header.get("accession")
    form = header.get("form")
    if not isinstance(acc, str) or not ACCESSION.fullmatch(acc) or form not in allowed or meta.get("role") != role:
        fail("header filing identity mismatch")
    p, f = day(meta.get("report_period")), day(meta.get("filing_date"))
    received = instant(meta.get("retrieved_at"), now)
    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/"
    if header.get("url") != folder + acc + "-index-headers.html" or p > f or f > received.date() or header.get("observed") != p.isoformat() or header.get("published") != f.isoformat() or meta.get("amendment") is not form.endswith("/A"):
        fail("header filing dates or URL mismatch")
    return cik, acc, form, p, f, folder

def document(raw, url, received_at, folder, filed, now):
    if not isinstance(url, str) or not url.startswith(folder) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}\.xml", url[len(folder):], re.I):
        fail("XML archive URL mismatch")
    if filed > instant(received_at, now).date():
        fail("XML predates filing")
    root = parse_xml(raw)
    return root, {"url":url,"received_at":received_at,"sha256":hashlib.sha256(raw).hexdigest()}

def common(cik, acc, form, p, f):
    return {"accession":acc,"form":form,"report_period":p.isoformat(),"filing_date":f.isoformat(),
            "actual_publication_timestamp":None,"amendment":form.endswith("/A"),
            "amends_accession":None,"coverage_complete":False,"investment_inference":None}

def normalize_form4(header, raw, *, url, received_at, now):
    cik, acc, form, p, f, folder = filing(header, {"4","4/A"}, "issuer", now)
    root, rcpt = document(raw,url,received_at,folder,f,now)
    if root.tag != "ownershipDocument" or val(root,"documentType") != form or day(val(root,"periodOfReport")) != p or norm_cik(val(root,"issuer/issuerCik")) != cik:
        fail("Form 4 body/header mismatch")
    owners = root.findall("reportingOwner")
    if not owners:
        fail("missing reporting owner")
    owner_ids = [norm_cik(val(o,"reportingOwnerId/rptOwnerCik")) for o in owners]
    if len(set(owner_ids)) != len(owner_ids):
        fail("duplicate reporting owner")
    table = path(root,"nonDerivativeTable",optional=True)
    derivatives = path(root,"derivativeTable",optional=True)
    rows = []
    for i, t in enumerate(table.findall("nonDerivativeTransaction") if table is not None else []):
        d = day(val(t,"transactionDate/value"))
        direction = val(t,"transactionAmounts/transactionAcquiredDisposedCode/value")
        code = val(t,"transactionCoding/transactionCode")
        if not p <= d <= f or direction not in {"A","D"} or not re.fullmatch(r"[A-Z]",code):
            fail("transaction date or code invalid")
        price_node = path(t,"transactionAmounts/transactionPricePerShare",optional=True)
        price = val(price_node,"value",optional=True) if price_node is not None else None
        rows.append({"row":i+1,"security_title":val(t,"securityTitle/value"),"transaction_date":d.isoformat(),
                     "transaction_code":code,"acquired_disposed_code":direction,
                     "shares_decimal":numeric(val(t,"transactionAmounts/transactionShares/value")),
                     "reported_price_per_share_decimal":numeric(price) if price is not None else None,
                     "price_currency":None,"footnote_qualified":any(n.tag=="footnoteId" for n in t.iter()),
                     "ticker":None})
    if not rows:
        fail("no supported non-derivative transactions")
    return {**common(cik,acc,form,p,f),"schema":"georadar.sec.form4.nonderivative.v1","issuer_cik":cik,
            "reporting_owner_count":len(owners),"derivative_transactions_omitted":len(derivatives.findall("derivativeTransaction")) if derivatives is not None else 0,
            "source_receipt":rcpt,"transactions":rows}

def mmdd(s):
    if not re.fullmatch(r"\d{2}-\d{2}-\d{4}",s):
        fail("invalid 13F cover date")
    return datetime.strptime(s,"%m-%d-%Y").date()

def normalize_13f(header, cover_raw, table_raw, *, cover_url, table_url, cover_received_at, table_received_at, now):
    cik, acc, form, p, f, folder = filing(header,{"13F-HR","13F-HR/A"},"filer",now)
    # SEC changed nearest-thousand to nearest-dollar on 2023-01-03.
    # Older forms are unsupported, rather than silently scaling values.
    if f < date(2023,1,3) or cover_url == table_url:
        fail("unsupported value-unit era or duplicate document")
    cover, c = document(cover_raw,cover_url,cover_received_at,folder,f,now)
    table, t = document(table_raw,table_url,table_received_at,folder,f,now)
    if cover.tag != f"{{{F13}}}edgarSubmission" or table.tag != f"{{{TABLE}}}informationTable":
        fail("wrong 13F XML roots")
    if val(cover,"headerData/submissionType",F13) != form or norm_cik(val(cover,"headerData/filerInfo/filer/credentials/cik",F13)) != cik:
        fail("13F filer/form mismatch")
    if mmdd(val(cover,"headerData/filerInfo/periodOfReport",F13)) != p or mmdd(val(cover,"formData/coverPage/reportCalendarOrQuarter",F13)) != p:
        fail("13F period mismatch")
    expected_count=numeric(val(cover,"formData/summaryPage/tableEntryTotal",F13),integer=True)
    expected_value=numeric(val(cover,"formData/summaryPage/tableValueTotal",F13),integer=True)
    rows=[]
    for i, item in enumerate(table):
        if item.tag != f"{{{TABLE}}}infoTable":
            fail("unexpected 13F table entry")
        cusip=val(item,"cusip",TABLE)
        typ=val(item,"shrsOrPrnAmt/sshPrnamtType",TABLE)
        option=val(item,"putCall",TABLE,optional=True)
        discretion=val(item,"investmentDiscretion",TABLE)
        if not re.fullmatch(r"[0-9A-Z*@#]{9}",cusip) or typ not in {"SH","PRN"} or option not in {None,"Put","Call"} or discretion not in {"SOLE","DFND","OTR"}:
            fail("invalid 13F security type or discretion")
        rows.append({"row":i+1,"issuer_name":val(item,"nameOfIssuer",TABLE),"class_title":val(item,"titleOfClass",TABLE),
                     "cusip":cusip,"reported_value_usd_decimal":str(numeric(val(item,"value",TABLE),integer=True)),
                     "amount_decimal":numeric(val(item,"shrsOrPrnAmt/sshPrnamt",TABLE)),
                     "amount_type":typ,"put_call":option,"investment_discretion":discretion,
                     "other_manager":val(item,"otherManager",TABLE,optional=True),
                     "voting_authority":{k:str(numeric(val(item,"votingAuthority/"+x,TABLE),integer=True)) for k,x in [("sole","Sole"),("shared","Shared"),("none","None")]},
                     "issuer_cik":None,"ticker":None})
    if not rows or expected_count != len(rows) or expected_value != sum(int(r["reported_value_usd_decimal"]) for r in rows):
        fail("13F cover table count/value mismatch")
    omitted=val(cover,"formData/summaryPage/isConfidentialOmitted",F13)
    if omitted not in {"true","false","1","0"}:
        fail("unknown confidentiality marker")
    return {**common(cik,acc,form,p,f),"schema":"georadar.sec.13f.reported-holdings.v1","filer_cik":cik,
            "confidential_omitted":omitted in {"true","1"},"reported_table_count":expected_count,
            "reported_table_value_usd_decimal":str(expected_value),"cover_receipt":c,"table_receipt":t,"holdings":rows}
