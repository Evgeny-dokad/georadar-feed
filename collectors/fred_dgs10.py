"""DATA-07: standalone, read-only DGS10 / H.15 source proof. Not scheduled."""
import csv
import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

FRED = "https://fred.stlouisfed.org/graph/fredgraph.csv"
SERIES = "https://fred.stlouisfed.org/series/DGS10"
H15 = "https://www.federalreserve.gov/releases/h15/"
LIMIT = 2_000_000
MONTH = {s: i for i, s in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}
FULL = dict(zip("January February March April May June July August September October November December".split(), range(1, 13)))


def fail(message):
    raise ValueError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def day(s):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        fail("invalid day")
    return date.fromisoformat(s)


def number(s):
    if s in ("", ".", "n.a."):
        return None
    if not re.fullmatch(r"-?\d{1,2}(?:\.\d{1,6})?", s):
        fail("invalid percent")
    value = Decimal(s)
    if not Decimal("-20") <= value <= Decimal("50"):
        fail("percent out of bounds")
    return value


def fred_rows(raw, ceiling, floor):
    rows = csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    header = next(rows, None)
    if header not in (["observation_date", "DGS10"], ["DATE", "DGS10"]):
        fail("unexpected FRED series schema")
    out = {}
    for row in rows:
        if len(row) != 2:
            fail("malformed FRED row")
        d = day(row[0])
        if d in out or not floor <= d <= ceiling:
            fail("duplicate or out-of-range FRED day")
        out[d] = number(row[1])
    nonmissing = {d: v for d, v in out.items() if v is not None}
    if not nonmissing:
        fail("no FRED observations")
    return nonmissing


class Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.page = [], []
        self.depth = 0
        self.table = self.row = self.cell = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        if tag == "table":
            self.depth += 1
            if self.depth == 1:
                self.table = []
        elif self.depth == 1 and tag == "tr":
            self.row = []
        elif self.depth == 1 and tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        if self.depth == 1 and tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif self.depth == 1 and tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.depth:
            if self.depth == 1:
                self.tables.append(self.table)
                self.table = self.row = self.cell = None
            self.depth -= 1

    def handle_data(self, data):
        if not self.skip:
            self.page.append(data)
            if self.depth == 1 and self.cell is not None:
                self.cell.append(data)


def h15_rows(raw, ceiling):
    parser = Tables()
    parser.feed(raw.decode("utf-8"))
    parser.close()
    page = " ".join(" ".join(parser.page).split())
    dates = re.findall(r"Release date:\s*([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})", page)
    if len(dates) != 1 or dates[0][0] not in FULL:
        fail("missing or ambiguous H.15 release date")
    month, d, y = dates[0]
    published = date(int(y), FULL[month], int(d))
    if published > ceiling:
        fail("future release")
    candidates = []
    for table in parser.tables:
        headers = []
        for row in table:
            if not row or row[0] != "Instruments":
                continue
            h = []
            for cell in row[1:]:
                m = re.fullmatch(r"(\d{4})\s+([A-Z][a-z]{2})\s+(\d{1,2})", cell)
                if not m or m[2] not in MONTH:
                    h = []
                    break
                h.append(date(int(m[1]), MONTH[m[2]], int(m[3])))
            if h:
                headers.append(h)
        if not headers:
            continue
        if len(headers) != 1:
            fail("ambiguous H.15 header")
        days = headers[0]
        if days != sorted(set(days)) or max(days) > published:
            fail("H.15 invalid observation dates")
        nominal = False
        section = False
        matched = []
        for row in table:
            if not row:
                continue
            tag = row[0]
            if tag == "Treasury constant maturities":
                section = True
                nominal = False
            elif section and re.fullmatch(r"Nominal(?:\s*9)?", tag):
                nominal = True
            elif re.match(r"Inflation[- ]indexed", tag, re.I):
                nominal = False
                section = False
            elif section and nominal and tag == "10-year":
                if len(row) != len(days) + 1:
                    fail("H.15 row/header mismatch")
                matched.append(dict(zip(days, map(number, row[1:]))))
        if len(matched) != 1:
            fail("missing or ambiguous nominal 10-year row")
        candidates.append(matched[0])
    if len(candidates) != 1:
        fail("missing or ambiguous H.15 rate table")
    return published, {d: v for d, v in candidates[0].items() if v is not None}


def build(fred_raw, h15_raw, received_at, floor):
    if received_at.tzinfo is None or received_at.utcoffset() is None:
        fail("receipt time missing timezone")
    ceiling = received_at.astimezone(ZoneInfo('America/New_York')).date()
    if len(fred_raw) > LIMIT or len(h15_raw) > LIMIT:
        fail("source response too large")
    fred = fred_rows(fred_raw, ceiling, floor)
    release_day, h15 = h15_rows(h15_raw, ceiling)
    if not h15 or max(fred) != max(h15):
        fail("FRED and H.15 newest observations differ")
    latest = max(fred)
    overlap = fred.keys() & h15.keys()
    if any(fred[d] != h15[d] for d in overlap):
        fail("FRED and H.15 conflicting observations")
    if latest.weekday() >= 5 or latest > release_day:
        fail("invalid daily reference date")
    return {
        "schema": "georadar.dgs10.daily-reference.v1",
        "instrument": "US10Y", "series": "DGS10", "value_percent": str(fred[latest]),
        "observation_date": latest.isoformat(),
        "h15_release_date": release_day.isoformat(),
        "received_at": received_at.astimezone(timezone.utc).isoformat(),
        "kind": "official_daily_reference", "live": False,
        "source_url": SERIES, "h15_url": H15,
        "fred_sha256": digest(fred_raw), "h15_sha256": digest(h15_raw),
    }


def fetch(url):
    with urlopen(Request(url, headers={"User-Agent": "GEORADAR public economic-data reader"}), timeout=15) as response:
        if response.status != 200 or response.geturl().split("?")[0].lower() != url.split("?")[0].lower():
            fail("unexpected response status or URL")
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        fail("source response too large")
    return raw


def collect(fetcher=fetch, clock=lambda: datetime.now(timezone.utc)):
    today = clock().astimezone(ZoneInfo('America/New_York')).date()
    floor = today - timedelta(days=14)
    fred_raw = fetcher(FRED + "?" + urlencode({"id": "DGS10", "cosd": floor.isoformat(), "coed": today.isoformat()}))
    h15_raw = fetcher(H15)
    return build(fred_raw, h15_raw, clock(), floor)


def main():
    print(json.dumps(collect(), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
