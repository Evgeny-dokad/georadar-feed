"""DATA-10/SCR-07, pure adapter for official USAspending spending_by_award.

No network, database, scheduler, account or agent. Output is a preview for
the existing 'contracts' collection, NOT an instruction to write. The search
table is an award-level report, not a transaction, payment, verified issuer,
current obligation change or independent confirmation.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
import hashlib
import json
import re

ENDPOINT = "https://api.usaspending.gov/api/v2/search/spending_by_award/"
DOC = "https://api.usaspending.gov/docs/intro-tutorial"
ID = re.compile(r"CONT_AWD_[A-Za-z0-9_-]{5,106}\Z")
PIID = re.compile(r"[A-Za-z0-9-]{1,45}\Z")
MAX_BYTES = 1_000_000
MAX_ROWS = 100
MAX_AMOUNT = Decimal("90000000000000")
ALLOWED_ROW_FIELDS = ("internal_id", "Award ID", "Recipient Name", "Start Date",
                      "End Date", "Award Amount", "Awarding Agency",
                      "Awarding Sub Agency", "Award Type", "generated_internal_id")

def _stamp(s):
    if not isinstance(s,str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)",s):
        raise ValueError("clock")
    return datetime.fromisoformat(s.replace("Z","+00:00")).astimezone(timezone.utc)

def _day(s):
    if not isinstance(s,str) or not re.fullmatch(r"\d{4}-\d\d-\d\d",s):
        raise ValueError("date")
    return date.fromisoformat(s)

def _text(s,maxlen=200):
    if not isinstance(s,str) or s != s.strip() or not s or len(s)>maxlen or any(ord(c)<32 or ord(c)==127 or c in "<>" for c in s):
        raise ValueError("text")
    return s

def _amount(v):
    if v is None: return None
    if isinstance(v,bool) or type(v) not in (int,Decimal): raise ValueError("amount")
    d=Decimal(v)
    if not d.is_finite() or abs(d)>MAX_AMOUNT or d.quantize(Decimal("0.01"))!=d:
        raise ValueError("amount")
    return format(d.quantize(Decimal("0.01")),"f")

def _pairs(pairs):
    out={}
    for k,v in pairs:
        if k in out: raise ValueError("duplicate json key")
        out[k]=v
    return out

def _bad_constant(_): raise ValueError("invalid number")

def _row(row, received, clock):
    if not isinstance(row,dict) or any(k not in row for k in ALLOWED_ROW_FIELDS):
        raise ValueError("format")
    # Generated award key is scoped by the portal; a display PIID alone is
    # not a unique award and affiliations are NOT established by company names.
    gid=row["generated_internal_id"]
    piid=row["Award ID"]
    if not isinstance(gid,str) or not ID.fullmatch(gid) or not isinstance(piid,str) or not PIID.fullmatch(piid) or not gid.startswith("CONT_AWD_"+piid+"_"):
        raise ValueError("award identity")
    internal=row["internal_id"]
    if type(internal) is not int or not 0<internal<=2**53-1: raise ValueError("internal identity")
    name=_text(row["Recipient Name"])
    agency=_text(row["Awarding Agency"])
    sub=_text(row["Awarding Sub Agency"])
    start=_day(row["Start Date"])
    end=_day(row["End Date"]) if row["End Date"] is not None else None
    if start>clock.date() or end is not None and end<start:
        raise ValueError("chronology")
    typ=_text(row["Award Type"],100) if row["Award Type"] is not None else None
    amount=_amount(row["Award Amount"])
    url="https://www.usaspending.gov/award/"+gid
    detail="Дата начала периода исполнения (не дата публикации): "+start.isoformat()+"."
    if end is not None: detail+=" Дата окончания по записи: "+end.isoformat()+"."
    detail+=" Сумма Award Amount из поисковой выдачи; обязательство, потенциальный потолок и платежи отдельно не подтверждены. Привязка к тикеру не подтверждена."
    # No invented original publication date, event date or lifecycle revision
    # clock. at is explicit period-start label for the existing read-only UI.
    return {"event_id":"usaspending:"+gid,"award_id":piid,"generated_award_id":gid,
            "source_internal_id":internal,"recipient_name_reported":name,
            "award_type_reported":typ,"stage":"award","at":start.isoformat(),
            "at_basis":"period_start_date","period_start_date":start.isoformat(),
            "period_end_date":end.isoformat() if end else None,
            "title":"Контракт по записи USAspending: "+name,
            "t":"","agency":agency,"subagency":sub,
            "amount":("USD "+amount+" · Award Amount по записи") if amount is not None else "",
            "award_amount_reported_usd":amount,"obligated_usd":None,"potential_ceiling_usd":None,"paid_usd":None,
            "detail":detail,"status":"statement","verified":False,
            "src":"USAspending.gov · Award Search","source":"USAspending.gov · Award Search",
            "url":url,"retrieved_at":received,"received_at":received,
            "sources":[{"url":url,"name":"USAspending.gov","underlying_origin":"usaspending.gov","retrieved_at":received}]}

def preview_awards(raw, *, endpoint, received_at, now):
    """Return bounded row preview, diagnostics and exact raw hash.

    Treat the response as data: caller must prove trusted transport and request
    binding. Do not write anything, fetch more pages, or treat an incomplete
    result as absence of awards. Conflicting same-key observations have no
    revision clock and are quarantined rather than ordered by receipt.
    """
    if endpoint != ENDPOINT or not isinstance(raw,bytes) or len(raw)>MAX_BYTES: raise ValueError("source")
    received,clock=_stamp(received_at),_stamp(now)
    if received>clock: raise ValueError("clock conflict")
    env=json.loads(raw.decode("utf-8"),parse_float=Decimal,
                   parse_constant=_bad_constant,object_pairs_hook=_pairs)
    if not isinstance(env,dict) or env.get("spending_level")!="awards": raise ValueError("spending level")
    rows=env.get("results")
    metadata=env.get("page_metadata")
    limit=env.get("limit")
    if not isinstance(rows,list) or type(limit) is not int or not 1<=limit<=MAX_ROWS or len(rows)>limit or not isinstance(metadata,dict) or type(metadata.get("hasNext")) is not bool or type(metadata.get("page")) is not int or metadata["page"]<1:
        raise ValueError("pagination")
    good={};conflicts=set();uncertain=set();reason_counts={};dups=0
    for row in rows:
        try: item=_row(row,received_at,received)
        except (ValueError,TypeError,OverflowError) as e:
            code=str(e)
            code=code if code in {"format","award identity","internal identity","text","date","chronology","amount"} else "malformed"
            reason_counts[code]=reason_counts.get(code,0)+1
            # Same exact portal key with an inconsistent malformed revision:
            # suppress an otherwise valid candidate, do not silently pick it.
            suspect=row.get("generated_internal_id") if isinstance(row,dict) else None
            if isinstance(suspect,str) and ID.fullmatch(suspect):
                uncertain.add(suspect)
                if suspect in good:
                    conflicts.add(suspect);del good[suspect]
            continue
        key=item["generated_award_id"]
        if key in uncertain: conflicts.add(key);continue
        if key in conflicts: continue
        if key in good:
            if good[key]==item: dups+=1
            else: conflicts.add(key);del good[key]
        else: good[key]=item
    # A result page never establishes total source coverage, even hasNext=false.
    return {"contracts":[good[k] for k in sorted(good)],"evidence":{
        "source":ENDPOINT,"retrieved_at":received_at,
        "raw_sha256":hashlib.sha256(raw).hexdigest(),"rows":len(rows),
        "admitted":len(good),"duplicates":dups,"conflicting_awards":len(conflicts),
        "rejected":reason_counts,"page":metadata["page"],"has_next":metadata["hasNext"],
        "full_coverage_verified":False,"issuer_attribution_verified":False,
        "revision_clock_verified":False,"write_authorized":False}}
