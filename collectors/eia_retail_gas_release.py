"""GI-11: explicit read-only EIA national retail gasoline release preview.

No map/quote/DB writer. The fixed official historical series is the sole data
source; national retail consumer prices only, not facilities or operational data.
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from zoneinfo import ZoneInfo

URL = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?f=W&n=PET&s=EMM_EPMR_PTE_NUS_DPG"
SOURCE = "U.S. Energy Information Administration"
SERIES = "EMM_EPMR_PTE_NUS_DPG"
TITLE = "Weekly U.S. Regular All Formulations Retail Gasoline Prices (Dollars per Gallon)"
SCHEDULE = "https://www.eia.gov/petroleum/gasdiesel/schedule.php"
MAX_BYTES = 512 * 1024
MONTHS = ("Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec")
NY = ZoneInfo("America/New_York")


class PreviewError(ValueError):
    pass


def clean(s):
    return " ".join(s.split())


class SeriesTable(HTMLParser):
    """Only fixed title and dnav TD/TR shape; never execute HTML/script."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = None
        self.in_title = False
        self.title_parts = []
        self.rows = []
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            if self.title is not None or self.in_title:
                raise PreviewError("duplicate-title")
            self.in_title = True
        elif tag == "tr":
            self.row = []
            self.cell = None
        elif tag == "td" and self.row is not None:
            self.cell = [dict(attrs).get("class", ""), []]

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        if self.cell is not None:
            self.cell[1].append(data)

    def handle_endtag(self, tag):
        if tag == "title" and self.in_title:
            self.title = clean("".join(self.title_parts))
            self.in_title = False
        elif tag == "td" and self.cell is not None and self.row is not None:
            cls, parts = self.cell
            self.row.append((cls,clean("".join(parts))))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if len(self.rows) >= 5000:
                raise PreviewError("row-limit")
            self.rows.append(self.row)
            self.row = self.cell = None


def us_date(text):
    if not isinstance(text,str) or not re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}",text):
        raise PreviewError("invalid-release-date")
    try:
        m,d,y = map(int,text.split("/"))
        return date(y,m,d)
    except ValueError:
        raise PreviewError("invalid-release-date") from None


def utc_clock(value):
    if not isinstance(value,datetime) or value.utcoffset() is None:
        raise PreviewError("invalid-receipt-clock")
    return value.astimezone(timezone.utc)


def stamp(value):
    return utc_clock(value).isoformat().replace("+00:00","Z")


def release_labels(rows):
    fields = {"Release Date:": [],"Next Release Date:": []}
    for row in rows:
        for cls,value in row:
            if cls == "F2":
                for field in fields:
                    if value.startswith(field):
                        fields[field].append(us_date(value[len(field):].strip()))
    if any(len(v) != 1 for v in fields.values()):
        raise PreviewError("missing-or-duplicate-release-label")
    return fields["Release Date:"][0],fields["Next Release Date:"][0]


def month_key(d):
    return f"{d.year:04d}-{MONTHS[d.month-1]}"


def series_value(rows, observation):
    # Bind the exact month row and exact calendar day; never use last number
    # from a stale page, adjacent row, or other series. All values in this
    # row must match ordered weekly dates and documented decimal scale.
    candidates=[]
    for row in rows:
        if not row or row[0][0]!="B6":
            continue
        m=re.fullmatch(r"(\d{4})-("+"|".join(MONTHS)+r")",row[0][1])
        if not m:
            continue
        y,mo=int(m[1]),MONTHS.index(m[2])+1
        if (y,mo)>(observation.year,observation.month) and any(v for _,v in row[1:]):
            raise PreviewError("future-observation-month")
        if row[0][1]==month_key(observation):
            candidates.append(row)
    if len(candidates)!=1:
        raise PreviewError("missing-or-duplicate-observation-month")
    cells=candidates[0][1:]
    if len(cells)!=10 or [c[0] for c in cells]!=["B5","B3"]*5:
        raise PreviewError("ambiguous-weekly-row")
    price=None
    prior=None
    blank=False
    for i in range(0,10,2):
        ds,raw=cells[i][1],cells[i+1][1]
        if not ds and not raw:
            blank=True
            continue
        if blank or not re.fullmatch(r"\d{2}/\d{2}",ds) or not raw:
            raise PreviewError("malformed-weekly-row")
        d=us_date(ds+"/"+str(observation.year))
        if d.month!=observation.month or d.weekday()!=0 or prior is not None and d-prior!=timedelta(days=7):
            raise PreviewError("ambiguous-weekly-date")
        prior=d
        if d>observation:
            raise PreviewError("future-observation")
        if raw in {"-","--","NA","W"}:
            continue
        if not re.fullmatch(r"[0-9]{1,3}\.\d{3}",raw) or Decimal(raw)<=0:
            raise PreviewError("invalid-retail-price")
        if d==observation:
            price=raw
    if price is None:
        raise PreviewError("missing-current-price")
    return price


def parse(raw, received, source_url=URL):
    """Decode one authenticated-transport response; does not itself fetch it.
    Caller-provided bytes/time are not a cryptographically authenticated proof.
    """
    receipt=utc_clock(received)
    if source_url!=URL or not isinstance(raw,bytes) or not 0<len(raw)<=MAX_BYTES or b"\0" in raw:
        raise PreviewError("invalid-source-or-size")
    try:
        parser=SeriesTable()
        parser.feed(raw.decode("utf-8",errors="strict"))
        parser.close()
    except (UnicodeError,RecursionError):
        raise PreviewError("invalid-html") from None
    if parser.title!=TITLE:
        raise PreviewError("wrong-series")
    published,next_release=release_labels(parser.rows)
    # Official methodology: Monday observation, Tuesday or Wednesday release.
    # Explicit next release label is the date; never manufacture a precise hour.
    if published.weekday() not in (1,2) or next_release.weekday() not in (1,2):
        raise PreviewError("unexpected-release-weekday")
    observation=published-timedelta(days=published.weekday())
    next_reference=next_release-timedelta(days=next_release.weekday())
    today=receipt.astimezone(NY).date()
    if next_reference-observation!=timedelta(days=7) or published>today or next_release<today:
        raise PreviewError("stale-or-contradictory-release")
    value=series_value(parser.rows,observation)
    retrieved=stamp(receipt)
    digest=hashlib.sha256(raw).hexdigest()
    shared={"t":"","type":"macro","src":SOURCE,"url":URL,
            "received_at":retrieved,"retrieved_at":retrieved,"underlying_origin":"us-eia",
            "sources":[{"name":SOURCE,"url":URL,"underlying_origin":"us-eia"}],
            "event_at":None,"event_status_at":None,"forecast":None,"impact":None,
            "series_id":SERIES,"unit":"USD per US gallon","source_receipt_sha256":digest}
    occurred={**shared,"event_id":"eia-retail-gas:"+observation.isoformat(),
              "title":"EIA: средняя розничная цена обычного бензина в США",
              "date":published.isoformat(),"event_status":"occurred","status":"estimate",
              "published_at":published.isoformat(),"publication_precision":"date",
              "observed_at":observation.isoformat(),"observation_precision":"date",
              "actual":value,
              "note":f"{value} USD/галлон; оценка национальной розничной цены за {observation.isoformat()}. Дата выпуска указана EIA, точное время неизвестно."}
    scheduled={**shared,"event_id":"eia-retail-gas:"+next_reference.isoformat(),
               "title":"EIA: следующий выпуск розничной цены обычного бензина в США",
               "date":next_release.isoformat(),"event_status":"scheduled","status":"statement",
               "published_at":None,"publication_precision":None,"observed_at":None,"observation_precision":None,
               "expected_reference_date":next_reference.isoformat(),"expected_reference_basis":"weekly Monday series",
               "actual":None,
               "note":"Дата следующего выпуска по EIA; точное время и значение не подтверждены."}
    return {"schema":"georadar.eia-retail-gas-release-preview.v1","state":"preview",
            "source_url":URL,"schedule_url":SCHEDULE,"received_at":retrieved,
            "sha256":digest,"bytes":len(raw),"series_id":SERIES,"coverage_complete":False,
            "live":False,"items":[occurred,scheduled]}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def fetch_preview(transport=None,clock=lambda:datetime.now(timezone.utc)):
    """One explicit GET only, bounded and no credentials/redirect/retry.
    Transport can be injected for offline tests; no default scheduling.
    """
    opener=transport if transport is not None else build_opener(NoRedirect()).open
    request=Request(URL,headers={"User-Agent":"GEORADAR public economic release preview",
                                "Accept":"text/html","Accept-Encoding":"identity"})
    started=utc_clock(clock())
    try:
        with opener(request,timeout=15) as r:
            if r.status!=200 or r.geturl()!=URL or r.headers.get_content_type()!="text/html":
                raise PreviewError("unexpected-http-response")
            body=r.read(MAX_BYTES+1)
            received=utc_clock(clock())
    except (OSError,HTTPError):
        raise PreviewError("source-unavailable") from None
    if received<started:
        raise PreviewError("clock-regression")
    packet=parse(body,received)
    packet["request_started_at"]=stamp(started)
    return packet


def main(argv=None):
    p=argparse.ArgumentParser(description="Disabled-by-default EIA national retail release preview")
    p.add_argument("--fetch-preview",action="store_true",help="opt in to one public HTTPS request; stdout only")
    args=p.parse_args(argv)
    if not args.fetch_preview:
        p.error("explicit --fetch-preview required")
    try:
        print(json.dumps(fetch_preview(),ensure_ascii=False,allow_nan=False))
        return 0
    except PreviewError as exc:
        print(json.dumps({"state":"unavailable","reason":str(exc)}))
        return 2


if __name__=="__main__":
    sys.exit(main())
