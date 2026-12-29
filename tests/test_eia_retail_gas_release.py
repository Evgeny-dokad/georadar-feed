"""GI-11 bounded EIA national retail release parser, offline fixtures."""
import contextlib
import io
import json
import unittest
from datetime import datetime, timezone
from email.message import Message
from hashlib import sha256
from unittest.mock import patch
from collectors import eia_retail_gas_release as e


NOW=datetime(2026,12,28,19,50,4,895336,tzinfo=timezone.utc)
TITLE=e.TITLE


def row(month="2026-Dec", pairs=(("12/07","3.100"),("12/14","3.200"),("12/21","3.300"),("",""),("",""))):
    return "<tr><td class='B6'>&nbsp;"+month+"</td>"+"".join(
        "<td class='B5'>"+d+"&nbsp;</td><td class='B3'>"+v+"&nbsp;</td>" for d,v in pairs)+"</tr>"


def page(rows=None,title=TITLE,published="12/22/2026",following="12/29/2026"):
    return ("<html><head><title>"+title+"</title></head><body><table>"+(row() if rows is None else rows)
            +"</table><table><tr><td class='F2'>Release Date: "+published+"</td></tr>"
            +"<tr><td class='F2'>Next Release Date: "+following+"</td></tr></table></body></html>").encode()


class Reply:
    def __init__(self,body=None,status=200,url=e.URL,content_type="text/html"):
        self.body=page() if body is None else body;self.status=status;self.url=url
        self.headers=Message();self.headers["Content-Type"]=content_type
        self.bound=None
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def geturl(self): return self.url
    def read(self,n):
        self.bound=n
        return self.body[:n]


class ReleaseTests(unittest.TestCase):
    def reject(self,raw,reason=None,received=NOW):
        with self.assertRaises(e.PreviewError) as cm:
            e.parse(raw,received)
        if reason is not None:
            self.assertEqual(str(cm.exception),reason)
    def test_exact_clock_separation_and_macro_shape(self):
        raw=page();r=e.parse(raw,NOW);self.assertEqual(r["sha256"],sha256(raw).hexdigest())
        a,b=r["items"]
        self.assertEqual((a["observed_at"],a["published_at"],a["received_at"]),("2026-12-21","2026-12-22","2026-12-28T19:50:04.895336Z"))
        self.assertEqual(a["actual"],"3.300");self.assertEqual(a["unit"],"USD per US gallon")
        self.assertEqual((b["date"],b["event_status"],b["expected_reference_date"]),("2026-12-29","scheduled","2026-12-28"))
        self.assertEqual(a["event_status"],"occurred");self.assertFalse(r["live"])
        for x in (a,b):
            self.assertEqual((x["t"],x["type"]),("","macro"))
            self.assertIsNone(x["event_at"]);self.assertIsNone(x["forecast"]);self.assertIsNone(x["impact"])
            self.assertNotIn("verified",x);self.assertEqual(x["source_receipt_sha256"],r["sha256"])
        self.assertIsNone(b["actual"]);self.assertIsNone(b["observed_at"]);self.assertIsNone(b["published_at"])
    def test_wednesday_holiday_release_and_stable_id(self):
        r=e.parse(page(rows=row("2027-Jan",(("01/04","3.100"),("01/11","3.200"),("01/18","3.300"),("",""),("",""))),
                       published="1/20/2027",following="1/26/2027"),
                  datetime(2027,1,21,12,tzinfo=timezone.utc))
        self.assertEqual(r["items"][0]["observed_at"],"2027-01-18")
        self.assertEqual(r["items"][0]["event_id"],"eia-retail-gas:2027-01-18")
        self.assertEqual(r["items"][0]["published_at"],"2027-01-20")
    def test_month_and_year_boundary(self):
        r=e.parse(page(rows=row("2026-Dec",(("12/07","3.1"+"00"),("12/14","3.200"),("12/21","3.300"),("12/28","3.400"),("",""))),
                       published="12/29/2026",following="1/5/2027"),datetime(2026,12,31,12,tzinfo=timezone.utc))
        self.assertEqual(r["items"][1]["event_id"],"eia-retail-gas:2027-01-04")
    def test_wrong_series_and_source(self):
        self.reject(page(title="Weekly U.S. Diesel Retail Prices"),"wrong-series")
        with self.assertRaises(e.PreviewError): e.parse(page(),NOW,"https://example.test")
    def test_duplicate_or_missing_release_label(self):
        self.reject(page().replace(b"</table></body>",b"<tr><td class='F2'>Release Date: 12/22/2026</td></tr></table></body>"),"missing-or-duplicate-release-label")
        self.reject(page().replace(b"Next Release Date:",b"Next release:"),"missing-or-duplicate-release-label")
    def test_release_day_and_chronology(self):
        for pub,nxt in [("12/21/2026","12/29/2026"),("12/22/2026","1/5/2027"),("12/29/2026","1/5/2027"),("2/30/2026","3/3/2026")]:
            self.reject(page(published=pub,following=nxt))
        self.reject(page(),received=datetime(2026,12,30,12,tzinfo=timezone.utc))
        self.reject(page(),received=datetime(2026,12,20,12,tzinfo=timezone.utc))
        self.reject(page(),received=NOW.replace(tzinfo=None))
    def test_conflicting_future_month_or_day(self):
        self.reject(page(rows=row()+row("2027-Jan",(("01/04","3.100"),("",""),("",""),("",""),("","")))),"future-observation-month")
        self.reject(page(rows=row(pairs=(("12/07","3.100"),("12/14","3.200"),("12/21","3.300"),("12/28","3.400"),("","")))),"future-observation")
    def test_duplicate_or_missing_month(self):
        self.reject(page(rows=row()+row()),"missing-or-duplicate-observation-month")
        self.reject(page(rows=row("2026-Nov")),"missing-or-duplicate-observation-month")
    def test_duplicate_date_or_bad_calendar_row(self):
        for ds in ("12/14","12/22","11/23","12/20"):
            self.reject(page(rows=row(pairs=(("12/07","3.100"),("12/14","3.200"),(ds,"3.300"),("",""),("","")))))
        self.reject(page().replace(b"class='B5'",b"class='B3'",1),"ambiguous-weekly-row")
    def test_missing_or_invalid_price_not_zero(self):
        for bad in ("-","--","NA","W","0.000","-3.300","3.3","3,300","NaN","3.300 USD",""):
            self.reject(page(rows=row(pairs=(("12/07","3.100"),("12/14","3.200"),("12/21",bad),("",""),("","")))))
    def test_blank_then_data_rejected(self):
        self.reject(page(rows=row(pairs=(("12/07","3.100"),("",""),("12/21","3.300"),("",""),("","")))))
    def test_size_utf8_and_nul(self):
        for b in (b"",b"\x00",b"\xff",b"x"*(e.MAX_BYTES+1)):
            self.reject(b)
    def test_duplicate_title_rejects(self):
        self.reject(page().replace(b"</head>",b"<title>Extra</title></head>"),"duplicate-title")
    def test_request_opt_in_bounded_one_get(self):
        response=Reply();calls=[]
        def opener(req,timeout):
            calls.append((req,timeout));return response
        r=e.fetch_preview(opener,clock=lambda:NOW)
        self.assertEqual(response.bound,e.MAX_BYTES+1);self.assertEqual(len(calls),1)
        req,timeout=calls[0];self.assertEqual(req.full_url,e.URL);self.assertEqual(req.get_method(),"GET")
        self.assertIsNone(req.get_header("Authorization"));self.assertEqual(timeout,15)
        self.assertEqual(r["request_started_at"],r["received_at"])
    def test_http_failure_wrong_endpoint_type_and_redirect(self):
        for response in (Reply(status=302),Reply(status=500),Reply(url="https://example.test"),Reply(content_type="application/json")):
            with self.assertRaises(e.PreviewError):
                e.fetch_preview(lambda *a,**k:response,clock=lambda:NOW)
    def test_transport_exception_clock_regression_oversize(self):
        def fail(*a,**k): raise OSError("network error")
        with self.assertRaises(e.PreviewError): e.fetch_preview(fail,clock=lambda:NOW)
        it=iter([NOW,NOW.replace(second=3)])
        with self.assertRaises(e.PreviewError): e.fetch_preview(lambda *a,**k:Reply(),clock=lambda:next(it))
        with self.assertRaises(e.PreviewError): e.fetch_preview(lambda *a,**k:Reply(body=b"x"*(e.MAX_BYTES+10)),clock=lambda:NOW)
    def test_source_derived_reduced_factual_row(self):
        # Official national series on 2026-12-28: latest Monday price only.
        raw=page(rows=row(pairs=(("12/07","3.464"),("12/14","3.393"),("12/21","3.324"),("",""),("",""))))
        self.assertEqual(e.parse(raw,NOW)["items"][0]["actual"],"3.324")
    def test_disabled_cli(self):
        with patch.object(e,"fetch_preview",return_value={"state":"preview"}) as mocked,contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):e.main([])
            mocked.assert_not_called()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(e.main(["--fetch-preview"]),0)
                self.assertEqual(json.loads(out.getvalue())["state"],"preview")


if __name__=="__main__":
    unittest.main()
