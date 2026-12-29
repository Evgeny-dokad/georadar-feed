"""SCR-03: offline, evidence-gated finance.metrics preview.

Consumes the schema produced by DATA-05 PR20. No network or writes.
External proof objects carry independently verified context; this adapter only
checks their joins/shape/chronology, not source authenticity.
"""
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

SCHEMA = "georadar.sec.xbrl.filing-bound.v1"
NY = ZoneInfo("America/New_York")
MAX_SAFE = Decimal(2**53 - 1)
CONCEPTS = {
    "Revenues": ("revenue", "consolidated_total_revenue"),
    "SalesRevenueNet": ("revenue", "consolidated_total_revenue"),
    "RevenueFromContractWithCustomerExcludingAssessedTax": ("revenue", "consolidated_total_revenue"),
    "GrossProfit": ("gross_profit", "consolidated_gross_profit"),
    "NetCashProvidedByUsedInOperatingActivities": ("operating_cash_flow", "consolidated_operating_cash_flow"),
    "PaymentsToAcquirePropertyPlantAndEquipment": ("capex", "consolidated_capex_positive_outflow"),
    "CashAndCashEquivalentsAtCarryingValue": ("cash", "consolidated_cash_and_equivalents"),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def day(s):
    require(isinstance(s, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s), "invalid ISO date")
    return date.fromisoformat(s)


def instant(s, now):
    require(isinstance(s, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", s), "invalid UTC instant")
    t = datetime.fromisoformat(s.replace("Z","+00:00"))
    require(t <= now, "future evidence")
    return t


def digest(s):
    require(isinstance(s,str) and re.fullmatch(r"[0-9a-f]{64}",s), "missing raw evidence digest")
    return s


def sec_url(s):
    require(isinstance(s,str), "missing SEC URL")
    u=urlsplit(s)
    require(u.scheme=="https" and u.netloc in {"www.sec.gov","data.sec.gov"} and
            not u.query and not u.fragment and "\\" not in u.path and "%" not in u.path and
            ".." not in u.path.split("/"), "unsafe/wrong SEC source URL")
    return s


def receipt(record, now, url=None):
    require(isinstance(record,dict), "missing receipt")
    actual=sec_url(record.get("url"))
    require(url is None or actual==url, "receipt URL mismatch")
    digest(record.get("sha256"))
    return instant(record.get("received_at"),now)


def exact_number(s):
    require(isinstance(s,str) and len(s)<=202 and re.fullmatch(r"-?\d+(?:\.\d+)?",s), "invalid normalized decimal")
    try:
        d=Decimal(s)
    except InvalidOperation as e:
        raise ValueError("invalid exact decimal") from e
    require(d.is_finite() and abs(d)<=MAX_SAFE, "unsafe JS magnitude")
    f=float(d)
    require(Decimal.from_float(f)==d, "not exactly representable as JS Number")
    return int(d) if d==d.to_integral_value() else f


def attested(record, kind, cik, accession=None):
    require(isinstance(record,dict) and record.get("verified") is True and
            record.get("kind")==kind and record.get("issuer_cik")==cik and
            (accession is None or record.get("accession")==accession), "missing independent matching evidence")


def filing_url(url,cik,acc):
    prefix=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-','')}/"
    require(sec_url(url).startswith(prefix) and len(url)>len(prefix), "context URL not selected filing")
    return url


def reject_demo(value):
    stack=[(value,0)]
    visited=0
    while stack:
        item,depth=stack.pop()
        visited+=1
        require(depth<=30 and visited<=10000,"unbounded evidence")
        if isinstance(item,dict):
            require(item.get("_demo") is not True and item.get("_synthetic") is not True,"explicit synthetic evidence")
            stack.extend((v,depth+1) for v in item.values())
        elif isinstance(item,list):
            stack.extend((v,depth+1) for v in item)


def map_metrics(packet, *, binding, publication, contexts, now):
    """Atomic one-packet preview: {ticker,cik,finance:{metrics}}.
    Contexts must correspond one-to-one to selected facts; no partial output.
    """
    require(isinstance(now,datetime) and now.utcoffset() is not None, "missing evaluation clock")
    reject_demo([packet,binding,publication,contexts])
    require(isinstance(packet,dict) and packet.get("schema")==SCHEMA and
            packet.get("source")=="SEC EDGAR" and packet.get("coverage_complete") is False, "wrong fact contract")
    cik=packet.get("issuer_cik")
    require(isinstance(cik,str) and re.fullmatch(r"[0-9]{10}",cik) and int(cik)>0,"invalid issuer CIK")
    company=packet.get("companyfacts_receipt")
    submissions=packet.get("submissions_receipt")
    ct=receipt(company,now,f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
    st=receipt(submissions,now,f"https://data.sec.gov/submissions/CIK{cik}.json")
    attested(binding,"issuer_binding",cik)
    bt=receipt(binding,now,submissions["url"])
    require(binding["sha256"]==submissions["sha256"] and bt==st and
            binding.get("scope")=="unique_current_us_equity_ticker", "binding not same submissions receipt")
    ticker=binding.get("ticker")
    require(isinstance(ticker,str) and re.fullmatch(r"[A-Z][A-Z0-9-]{0,11}",ticker), "invalid exact ticker")
    rows=packet.get("rows")
    require(isinstance(rows,list) and 0<len(rows)<=120 and all(isinstance(r,dict) for r in rows),
            "invalid selected facts")
    require(isinstance(contexts,list) and len(contexts)==len(rows), "missing per-fact contexts")
    acc=rows[0].get("accession")
    require(isinstance(acc,str) and re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}",acc), "invalid accession")
    attested(publication,"actual_public_dissemination",cik,acc)
    pt=receipt(publication,now)
    require(publication["sha256"] not in {company["sha256"],submissions["sha256"]} and
            publication.get("event_basis")=="actual_publication_not_acceptance_or_filing_date",
            "publication evidence must be independent")
    published=instant(publication.get("publication_timestamp"),now)
    require(published<=min(pt,ct,st),"publication later than evidence receipt")
    published_day=published.astimezone(NY).date()
    out=[]
    keys=set()
    for fact,context in zip(rows,contexts):
        require(fact.get("issuer_cik")==cik and fact.get("accession")==acc and
                fact.get("taxonomy")=="us-gaap" and fact.get("unit")=="USD" and
                fact.get("form") in {"10-K","10-Q"} and fact.get("amendment") is False and
                fact.get("amends_accession") is None and fact.get("ticker") is None and
                fact.get("actual_publication_timestamp") is None and fact.get("acceptance_timestamp") is None and
                fact.get("publication_basis")=="SEC filing date, not publication instant","unsupported fact scope")
        concept=fact.get("concept")
        require(isinstance(concept,str) and concept in CONCEPTS,"unsupported concept")
        require(concept==rows[0].get("concept"),"mixed concept packet")
        metric,scope=CONCEPTS[concept]
        end=day(fact.get("observation_end"))
        start=day(fact["observation_start"]) if fact.get("observation_start") is not None else None
        report=day(fact.get("filing_report_period"))
        filed=day(fact.get("filing_date"))
        require(end<=report<=filed<=min(ct.date(),st.date()) and end<=published_day,"invalid fact chronology")
        attested(context,"consolidated_filing_context",cik,acc)
        xt=receipt(context,now)
        require(published<=xt,"context predates publication")
        url=filing_url(context["url"],cik,acc)
        require(context.get("taxonomy")=="us-gaap" and context.get("concept")==concept and
                context.get("unit")=="USD" and context.get("observation_start")==fact.get("observation_start") and
                context.get("observation_end")==fact.get("observation_end") and
                context.get("metric")==metric and context.get("metric_scope")==scope,
                "unverified comparable metric or period scope")
        basis=context.get("basis")
        if metric=="cash":
            require(basis=="point_in_time" and start is None,"cash must be instant")
        else:
            require(basis in {"quarter","annual"} and start is not None and start<end,"unproved quarter/annual basis")
            # Calendar bounds are sanity checks only, not the basis classifier.
            span=(end-start).days+1
            require(70<=span<=110 if basis=="quarter" else 350<=span<=380,"basis/duration mismatch")
        value=exact_number(fact.get("value_decimal"))
        require(metric not in {"cash","capex","revenue"} or value>=0,"invalid metric sign")
        key=(metric,start,end,basis)
        require(key not in keys,"duplicate selected period")
        keys.add(key)
        # Publication is not a price/observation timestamp. Fact receipt and
        # complete evidence receipt remain distinct from that publication.
        received=max(ct,st,bt,pt,xt)
        row={"metric":metric,"value":value,"unit":"money","currency":"USD",
             "accounting":"us_gaap","basis":basis,"period_end":end.isoformat(),
             "published_at":published_day.isoformat(),"publication_timestamp":publication["publication_timestamp"],
             "reported":True,"source":"SEC EDGAR · us-gaap:"+concept,
             "url":url,"retrieved_at":company["received_at"],
             "received_at":received.astimezone(timezone.utc).isoformat(),
             "issuer_cik":cik,"accession":acc,"original_decimal":fact["value_decimal"]}
        if start is not None:
            row["period_start"]=start.isoformat()
        out.append(row)
    return {"ticker":ticker,"cik":cik,"finance":{"metrics":out}}
