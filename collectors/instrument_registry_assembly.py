"""DATA-09: disabled assembly of externally attested temporal security aliases.

No network, storage, credentials, provider binding or automatic inference.
The original association preview must be replayed against raw acquired bytes.
An operator attestation is a trust boundary, not independent authentication here.
"""
import hashlib
import json
import re
from datetime import date, timedelta
from urllib.parse import urlsplit
from collectors.instrument_registry import preview, instant, NY, TICKER, SEC_URL

ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,31}:[A-Za-z0-9][A-Za-z0-9_.-]{1,95}\Z")
HEX = re.compile(r"[a-f0-9]{64}\Z")
ATT = re.compile(r"[A-Za-z0-9_.:-]{4,128}\Z")
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z")
MIC = {"XNAS","XNYS","XASE","ARCX"}
FIELDS = {"ticker","mic","cik","type","instrument_id","id_authority","authority_host",
          "source_name","source_url","document_date","received_at","as_of",
          "valid_from","valid_to","raw","sha256","verified","attestation_id"}

class Blocked(ValueError):
    pass

def require(ok, code):
    if not ok:
        raise Blocked(code)

def day(x):
    require(isinstance(x, str) and DAY.fullmatch(x), "date-invalid")
    try:
        return date.fromisoformat(x)
    except ValueError:
        raise Blocked("date-invalid") from None

def stamp(x):
    require(isinstance(x, str) and STAMP.fullmatch(x), "receipt-invalid")
    try:
        return instant(x)
    except ValueError:
        raise Blocked("receipt-invalid") from None

def authority_url(url, host, mode):
    require(isinstance(host,str) and len(host)<=253 and HOST.fullmatch(host), "authority-invalid")
    require(isinstance(url,str) and len(url)<=300 and not any(ord(c)<33 or ord(c)>126 for c in url), "source-url-invalid")
    try:
        u=urlsplit(url)
        require(u.scheme=="https" and u.netloc==host and u.hostname==host and
                u.username is None and u.password is None and u.port is None and
                u.path.startswith("/") and len(u.path)>1 and not u.query and not u.fragment and
                "\\" not in u.path and "%" not in u.path and all(p not in (".","..") for p in u.path.split("/")),
                "source-url-invalid")
    except (ValueError,TypeError):
        raise Blocked("source-url-invalid") from None
    # An independent authority must differ from both current association
    # sources. The operator must independently verify official domain ownership.
    require(not any(host==h or host.endswith("."+h) for h in ("sec.gov","yahoo.com")),
            "authority-not-independent")
    reserved=host.endswith((".example",".test",".invalid",".localhost",".local",".internal",".lan",".home",".corp",".onion")) or host in (
        "example.com","example.org","example.net") or host.endswith((".example.com",".example.org",".example.net"))
    require((mode=="synthetic" and reserved) or (mode=="operator-attested" and not reserved),
            "authority-mode-conflict")
    return url

def stable_id(a,t,cik):
    v=a["instrument_id"]
    require(isinstance(v,str) and ID.fullmatch(v), "instrument-id-invalid")
    ns,suffix=v.split(":",1)
    require(ns.lower() not in ("ticker","symbol","cik") and a["id_authority"]==ns and
            suffix.upper()!=t and suffix.lstrip("0")!=cik.lstrip("0"), "instrument-id-derived")
    return v

def quote_digest(q, mode):
    require(isinstance(q,dict), "quote-evidence-invalid")
    pending=[q];count=0
    while pending:
        value=pending.pop();count+=1
        require(count<=20000,"quote-evidence-invalid")
        if isinstance(value,dict):
            require(mode=="synthetic" or not (value.get("_demo") is True or value.get("_synthetic") is True),"synthetic-evidence")
            require(len(value)+len(pending)<=20000,"quote-evidence-invalid")
            pending.extend(value.values())
        elif isinstance(value,list):
            require(len(value)+len(pending)<=20000,"quote-evidence-invalid")
            pending.extend(value)
    payload=json.dumps(q,sort_keys=True,separators=(",",":"),ensure_ascii=False,allow_nan=False).encode("utf-8")
    require(len(payload)<=128*1024,"quote-evidence-invalid")
    return hashlib.sha256(payload).hexdigest()

def make_row(a, candidate, sec_sha, quote_sha, cutoff, mode):
    require(isinstance(a,dict) and set(a)==FIELDS, "attestation-shape")
    t,mic,cik,kind=(a[k] for k in ("ticker","mic","cik","type"))
    require(isinstance(t,str) and TICKER.fullmatch(t) and mic in MIC and
            isinstance(cik,str) and re.fullmatch(r"\d{10}",cik) and int(cik)>0 and kind=="equity",
            "identity-invalid")
    require(candidate["state"]=="candidate_only" and
            all(a[k]==candidate[k] for k in ("ticker","mic","cik","type","as_of")),
            "association-conflict")
    require(a["verified"] is True and isinstance(a["attestation_id"],str) and ATT.fullmatch(a["attestation_id"]),
            "operator-attestation-required")
    iid=stable_id(a,t,cik)
    url=authority_url(a["source_url"],a["authority_host"],mode)
    name=a["source_name"]
    require(isinstance(name,str) and 2<=len(name)<=80 and name==name.strip() and
            not any(ord(c)<32 or ord(c)==127 for c in name), "source-name-invalid")
    raw,sha=a["raw"],a["sha256"]
    require(isinstance(raw,bytes) and 0<len(raw)<=2_000_000 and isinstance(sha,str) and HEX.fullmatch(sha) and
            hashlib.sha256(raw).hexdigest()==sha, "source-bytes-digest-mismatch")
    observed,doc,lo,hi=(day(a[k]) for k in ("as_of","document_date","valid_from","valid_to"))
    rec=stamp(a["received_at"])
    sec_rec=stamp(candidate["sec_received_at"]);quote_rec=stamp(candidate["quote_received_at"])
    require(sec_rec<=cutoff and quote_rec<=cutoff and sec_rec.astimezone(NY).date()==observed and quote_rec.astimezone(NY).date()==observed, "association-receipt-invalid")
    # No inferred start/end. The terminal's open-ended interval would
    # otherwise attest an unknown future, so only explicitly finite evidence.
    require(lo<=observed<hi and observed<=doc<=rec.astimezone(NY).date() and rec<=cutoff and
            hi<=doc+timedelta(days=1) and hi<=cutoff.astimezone(NY).date()+timedelta(days=1),
            "alias-interval-unproven")
    source=f"{name} | {url}"
    require(len(source)<=500, "source-name-invalid")
    out={"instrument_id":iid,"ticker":t,"exchange":mic,"type":kind,"cik":cik,
         "valid_from":a["valid_from"],"valid_to":a["valid_to"],"source":source,"verified":True,
         "source_url":url,"source_authority":a["id_authority"],"source_document_date":a["document_date"],
         "source_received_at":a["received_at"],"source_sha256":sha,"as_of":a["as_of"],
         "attestation_id":a["attestation_id"],"association_sec_sha256":sec_sha,"association_quote_envelope_sha256":quote_sha,
         "association_sec_source":candidate["sec_source"],"association_quote_source":candidate["quote_source"],
         "association_sec_received_at":candidate["sec_received_at"],"association_quote_received_at":candidate["quote_received_at"]}
    if mode=="synthetic":
        out["_synthetic"]=True
    return out

def reject_overlaps(rows, key):
    by={}
    for r in rows:
        by.setdefault(key(r),[]).append(r)
    for group in by.values():
        group.sort(key=lambda r:(r["valid_from"],r["valid_to"]))
        # Exact duplicate rows have already been deduplicated. Every other
        # overlap is withheld rather than choosing the more recent source.
        for a,b in zip(group,group[1:]):
            require(a["valid_to"]<=b["valid_from"], "overlapping-aliases")

def assemble(proofs, now, mode):
    """Return an isolated terminal-contract preview; no partial output on conflict."""
    try:
        require(mode in ("synthetic","operator-attested"), "mode-invalid")
        cutoff=stamp(now)
        require(isinstance(proofs,list) and 0<len(proofs)<=128, "proof-count")
        rows,att_ids,bytes_seen,unassembled,requested={}, {}, 0,0,0
        id_issuers={}
        for p in proofs:
            require(isinstance(p,dict) and set(p)=={"sec_raw","sec_url","sec_received_at","quotes","association_cutoff","attestations"},
                    "association-shape")
            historical=stamp(p["association_cutoff"])
            require(historical<=cutoff and isinstance(p["sec_raw"],bytes) and
                    isinstance(p["attestations"],list) and len(p["attestations"])<=20000, "association-shape")
            bytes_seen+=len(p["sec_raw"])
            require(bytes_seen<=128*1024*1024, "size-limit")
            try:
                result=preview(p["sec_raw"],p["sec_url"],p["sec_received_at"],p["quotes"],p["association_cutoff"])
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                raise Blocked("association-unproven") from None
            candidates={r["ticker"]:r for r in result["rows"]}
            assembled_here=set()
            for a in p["attestations"]:
                requested+=1
                require(requested<=20000 and isinstance(a,dict) and isinstance(a.get("ticker"),str), "attestation-shape")
                t=a["ticker"]
                require(t in candidates, "association-unproven")
                raw=a.get("raw")
                require(isinstance(raw,bytes), "attestation-shape")
                bytes_seen+=len(raw)
                require(bytes_seen<=128*1024*1024, "size-limit")
                out=make_row(a,candidates[t],result["sec_sha256"],quote_digest(p["quotes"][t],mode),cutoff,mode)
                key=tuple(out[k] for k in ("instrument_id","ticker","exchange","valid_from","valid_to"))
                old=rows.get(key)
                require(old is None or old==out, "duplicate-evidence-conflict")
                att_id=out["attestation_id"]
                require(att_ids.get(att_id,key)==key, "duplicate-attestation-id")
                att_ids[att_id]=key
                issuer=(out["cik"],out["type"])
                require(id_issuers.get(out["instrument_id"],issuer)==issuer, "stable-id-issuer-conflict")
                id_issuers[out["instrument_id"]]=issuer
                rows[key]=out
                assembled_here.add(t)
            unassembled+=len(candidates)-len(assembled_here)
        require(bool(rows),"stable-alias-evidence-missing")
        final=list(rows.values())
        reject_overlaps(final,lambda r:(r["ticker"],r["exchange"]))
        reject_overlaps(final,lambda r:r["instrument_id"])
        final.sort(key=lambda r:(r["ticker"],r["exchange"],r["valid_from"],r["instrument_id"]))
        return {"state":"synthetic-preview" if mode=="synthetic" else "operator-attested-preview",
                "registry":final,"candidate_only_unassembled":unassembled,"write_enabled":False}
    except Blocked as e:
        return {"state":"blocked","code":str(e),"registry":[],"write_enabled":False}
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return {"state":"blocked","code":"invalid-proof","registry":[],"write_enabled":False}
