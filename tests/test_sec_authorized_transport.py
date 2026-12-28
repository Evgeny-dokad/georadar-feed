"""Mock-only DATA-05 transport tests. No live SEC traffic/contact identity.
The network opener and runtime contact-header generator are replaced by mocks;
the credential validator is tested separately with deliberately invalid placeholders.
"""
import dataclasses
from datetime import datetime, timezone
from email.message import Message
from http.client import IncompleteRead
import hashlib
import io
import json
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request
from collectors import sec_authorized_transport as t
from test_sec_companyfacts import fixture, CIK, ACC
from test_sec_ownership_xml import header, FORM4, COVER, TABLE, FOLDER

AT = "2026-12-28T19:00:00.000Z"
NOW = datetime(2026,12,28,21,tzinfo=timezone.utc)
CURL = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{CIK}.json"
SURL = f"https://data.sec.gov/submissions/CIK{CIK}.json"
HURL = FOLDER + ACC + "-index-headers.html"
HEADER_FIXTURE = b"<html><pre>synthetic header fixture; adapter result is independently mocked</pre></html>"
# Exact synthetic SGML and normalized output from the existing terminal
# normalizeSecHeader (PR282); not an SEC source specimen or contact.
CURRENT_REPORT_FIXTURES = json.loads(r'''{"headers":[{"url":"https://www.sec.gov/Archives/edgar/data/123456/000099999926000003/0000999999-26-000003-index-headers.html","requested_url":"https://www.sec.gov/Archives/edgar/data/123456/000099999926000003/0000999999-26-000003-index-headers.html","retrieved_at":"2026-12-28T19:00:00.000Z","header_text":"<SEC-DOCUMENT>0000999999-26-000003-index.html : 20261112\n<SEC-HEADER>0000999999-26-000003.hdr.sgml : 20261112\nACCESSION NUMBER: 0000999999-26-000003\nCONFORMED SUBMISSION TYPE: 8-K\nCONFORMED PERIOD OF REPORT: 20261110\nFILED AS OF DATE: 20261112\n<ACCEPTANCE-DATETIME>20261112123000\nFILER:\n CENTRAL INDEX KEY: 0000123456\n</SEC-HEADER>\n"},{"url":"https://www.sec.gov/Archives/edgar/data/123456/000099999926000004/0000999999-26-000004-index-headers.html","requested_url":"https://www.sec.gov/Archives/edgar/data/123456/000099999926000004/0000999999-26-000004-index-headers.html","retrieved_at":"2026-12-28T19:00:00.000Z","header_text":"<SEC-DOCUMENT>0000999999-26-000004-index.html : 20261201\n<SEC-HEADER>0000999999-26-000004.hdr.sgml : 20261201\nACCESSION NUMBER: 0000999999-26-000004\nCONFORMED SUBMISSION TYPE: 8-K/A\nCONFORMED PERIOD OF REPORT: 20261110\nFILED AS OF DATE: 20261201\n<ACCEPTANCE-DATETIME>20261201123000\nFILER:\n CENTRAL INDEX KEY: 0000123456\n</SEC-HEADER>\n"}],"rows":[{"cik":"0000123456","accession":"0000999999-26-000003","form":"8-K","observed":"2026-11-10","published":"2026-11-12","url":"https://www.sec.gov/Archives/edgar/data/123456/000099999926000003/0000999999-26-000003-index-headers.html","sec_meta":{"role":"filer","report_period":"2026-11-10","filing_date":"2026-11-12","acceptance_local":"2026-11-12T12:30:00","acceptance_timezone":null,"actual_publication_timestamp":null,"publication_basis":"public-archive-filing-date","retrieved_at":"2026-12-28T19:00:00.000Z","amendment":false,"amends_accession":null,"financial_value":null,"transaction_inference":null,"holdings_inference":null}},{"cik":"0000123456","accession":"0000999999-26-000004","form":"8-K/A","observed":"2026-11-10","published":"2026-12-01","url":"https://www.sec.gov/Archives/edgar/data/123456/000099999926000004/0000999999-26-000004-index-headers.html","sec_meta":{"role":"filer","report_period":"2026-11-10","filing_date":"2026-12-01","acceptance_local":"2026-12-01T12:30:00","acceptance_timezone":null,"actual_publication_timestamp":null,"publication_basis":"public-archive-filing-date","retrieved_at":"2026-12-28T19:00:00.000Z","amendment":true,"amends_accession":null,"financial_value":null,"transaction_inference":null,"holdings_inference":null}}]}''')

class Response(io.BytesIO):
    def __init__(self, raw, url, mime, *, status=200, length=None, extra=()):
        super().__init__(raw)
        self.status, self.url = status, url
        self.headers = Message()
        self.headers["Content-Type"] = mime
        if length is not None:
            self.headers["Content-Length"] = str(length)
        for name, value in extra:
            self.headers[name] = value
        self.max_read = 0

    def geturl(self):
        return self.url

    def read(self,n=-1):
        assert 0 < n <= 65536, "unbounded response read"
        self.max_read=max(self.max_read,n)
        return super().read(n)


class AuthorizedTransport(unittest.TestCase):
    def setUp(self):
        self.opener = Mock()
        self.clock = 0.0
        self.sleeps = []
        def sleep(n):
            self.sleeps.append(n)
            self.clock += n
        for p in [
            patch.object(t, "_opener", return_value=self.opener),
            patch.object(t, "_user_agent", return_value="MOCK-ONLY-NOT-A-CONTACT"),
            patch.object(t, "_stamp", return_value=AT),
            patch.object(t, "_now", return_value=NOW),
            patch.object(t.time, "monotonic", side_effect=lambda: self.clock),
            patch.object(t.time, "sleep", side_effect=sleep),
            patch.object(t, "_LAST_START", None),
        ]:
            p.start()
            self.addCleanup(p.stop)
        # No genuine/contact-shaped string is created for tests; all opens mocked.
        self.client = t.SecClient(identity=None, contact=None, genuine_contact_confirmed=False)

    def company(self, **over):
        kwargs=dict(cik=CIK, accession=ACC, form="10-K/A",taxonomy="us-gaap",concept="Revenue",unit="USD")
        kwargs.update(over)
        return self.client.preview_companyfacts(**kwargs)

    def _companies(self):
        a,b=fixture()
        c,s=json.dumps(a).encode(),json.dumps(b).encode()
        self.opener.open.side_effect=[Response(c,CURL,"application/json; charset=UTF-8",length=len(c)),Response(s,SURL,"application/json")]
        return c,s

    def _header(self, form="4"):
        self.opener.open.side_effect=[Response(HEADER_FIXTURE,HURL,"text/html")]
        r=self.client.fetch_ownership_header(cik=CIK,accession=ACC,form=form)
        row=header(form,"issuer" if form=="4" else "filer","2026-12-21" if form=="4" else "2026-09-30","2026-12-23" if form=="4" else "2026-11-10")
        row["sec_meta"]["retrieved_at"]=AT
        return r,row

    def test_exact_companyfacts_two_receipts_and_decimal(self):
        c,s=self._companies()
        result=self.company()
        self.assertTrue(result["transport_preview"])
        self.assertFalse(result["coverage_complete"])
        self.assertEqual(result["rows"][0]["value_decimal"],"9007199254740993")
        self.assertIsNone(result["rows"][0]["actual_publication_timestamp"])
        self.assertEqual(result["transport_receipts"],[
            dict(url=CURL,received_at=AT,sha256=hashlib.sha256(c).hexdigest(),content_type="application/json",size=len(c)),
            dict(url=SURL,received_at=AT,sha256=hashlib.sha256(s).hexdigest(),content_type="application/json",size=len(s)),
        ])
        self.assertEqual([a.args[0].full_url for a in self.opener.open.call_args_list],[CURL,SURL])
        for a in self.opener.open.call_args_list:
            req=a.args[0]
            self.assertEqual(req.get_method(),"GET")
            self.assertEqual(req.get_header("User-agent"),"MOCK-ONLY-NOT-A-CONTACT")
            self.assertEqual(req.get_header("Accept-encoding"),"identity")
            self.assertEqual(a.kwargs["timeout"],t.TIMEOUT)
        self.assertEqual(self.sleeps,[1.0])
        self.assertNotIn("MOCK-ONLY",str(result))

    def test_invalid_selectors_no_open(self):
        for bad in [
            {"cik":"0000000000"},{"cik":"1/2"},{"accession":"../wrong"},{"form":"4"},
            {"taxonomy":"unknown"},{"concept":"bad/path"},{"unit":"USD?query"},
        ]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.company(**bad)
        self.opener.open.assert_not_called()

    def test_mismatched_explicit_selected_form(self):
        self._companies()
        with self.assertRaisesRegex(t.SecTransportError,"selected-form-mismatch"):
            self.company(form="10-K")

    def test_reject_private_arbitrary_url_before_open(self):
        for url in ["https://sec.gov/submissions/CIK0000123456.json",CURL+"?foo=bar","http://data.sec.gov/api/xbrl/companyfacts/CIK0000123456.json","https://data.sec.gov.evil.invalid/submissions/CIK0000123456.json"]:
            with self.assertRaisesRegex(t.SecTransportError,"unsafe-request-url"):
                self.client._fetch(url,"json")
        self.opener.open.assert_not_called()

    def test_http_error_no_retry_no_body_or_contact_leak(self):
        for status in [301,403,404,429,500,503]:
            self.opener.reset_mock()
            self.opener.open.side_effect=HTTPError(CURL,status,"sensitive mock detail",{},io.BytesIO(b"secret"))
            with self.assertRaisesRegex(t.SecTransportError,"^http-"+str(status)+"$"):
                self.company()
            self.assertEqual(self.opener.open.call_count,1)

    def test_url_error_sanitized(self):
        self.opener.open.side_effect=URLError("sensitive mock detail")
        with self.assertRaisesRegex(t.SecTransportError,"^transport$"): self.company()
        self.assertEqual(self.opener.open.call_count,1)

    def test_truncated_http_body_sanitized(self):
        r=Response(b"{}",CURL,"application/json")
        r.read=lambda n: (_ for _ in ()).throw(IncompleteRead(b"mock raw detail"))
        self.opener.open.side_effect=[r]
        with self.assertRaisesRegex(t.SecTransportError,"^transport$"): self.company()
        self.assertEqual(self.opener.open.call_count,1)

    def test_redirect_handler_rejects_before_follow(self):
        fp=io.BytesIO(b"redirect body")
        with self.assertRaisesRegex(t.SecTransportError,"redirect"):
            t._NoRedirect().redirect_request(Request(CURL),fp,302,"redirect",{},SURL)
        self.assertTrue(fp.closed)
        self.opener.open.side_effect=[Response(b"{}",SURL,"application/json")]
        with self.assertRaisesRegex(t.SecTransportError,"redirect"): self.company()
        self.assertEqual(self.opener.open.call_count,1)

    def test_wrong_status_content_type_and_encoding(self):
        cases=[
            (Response(b"{}",CURL,"application/json",status=206),"http-status"),
            (Response(b"{}",CURL,"text/html"),"unexpected-content-type"),
            (Response(b"{}",CURL,"application/json; charset=utf-16"),"unexpected-content-type"),
            (Response(b"{}",CURL,"application/json",extra=[("Content-Encoding","gzip")]),"unsupported-content-encoding"),
            (Response(b"{}",CURL,"application/json",extra=[("Content-Type","application/json")]),"duplicate-response-header"),
        ]
        for resp,code in cases:
            self.opener.reset_mock()
            self.opener.open.side_effect=[resp]
            with self.assertRaisesRegex(t.SecTransportError,code): self.company()
            self.assertEqual(self.opener.open.call_count,1)

    def test_response_bounds_and_declared_length(self):
        with patch.dict(t._LIMITS,{"json":8}):
            for raw,length in [(b"123456789",None),(b"{}",9),(b"{}",3),(b"{}",0),(b"",None),(b"{}","-1")]:
                self.opener.open.side_effect=[Response(raw,CURL,"application/json",length=length)]
                with self.subTest(raw=raw,length=length), self.assertRaisesRegex(t.SecTransportError,"response-size"):
                    self.company()

    def test_body_deadline(self):
        r=Response(b"{}",CURL,"application/json")
        original=r.read
        def slow(n):
            self.clock += t.BODY_DEADLINE+1
            return original(n)
        r.read=slow
        self.opener.open.side_effect=[r]
        with self.assertRaisesRegex(t.SecTransportError,"response-deadline"): self.company()

    def test_cross_client_rate_is_process_wide(self):
        self._companies();self.company()
        other=t.SecClient(identity=None,contact=None,genuine_contact_confirmed=False)
        self.opener.open.side_effect=[Response(HEADER_FIXTURE,HURL,"text/html")]
        other.fetch_ownership_header(cik=CIK,accession=ACC,form="4")
        self.assertEqual(self.sleeps,[1.0,1.0])

    def test_header_receipt_input_same_bytes_and_no_contact(self):
        r,row=self._header()
        self.assertEqual(r.header_adapter_input()["header_text"],HEADER_FIXTURE.decode())
        self.assertEqual(r.header_adapter_input()["retrieved_at"],AT)
        self.assertEqual(r.metadata()["sha256"],hashlib.sha256(HEADER_FIXTURE).hexdigest())
        self.assertNotIn("header fixture",repr(r))

    def test_form4_compose_operator_normalized_header_aggregate_only(self):
        r,row=self._header()
        self.opener.open.side_effect=[Response(FORM4,FOLDER+"ownership.xml","text/xml")]
        result=self.client.preview_form4(cik=CIK,accession=ACC,form="4",header_receipt=r,normalized_header=row,xml_filename="ownership.xml")
        self.assertEqual(result["supported_transaction_count"],1)
        self.assertEqual(result["derivative_transactions_omitted"],1)
        self.assertFalse(result["coverage_complete"])
        self.assertNotIn("0000654321",str(result));self.assertNotIn("transactions",result)
        self.assertEqual(len(result["transport_receipts"]),2)

    def test_13f_compose_cover_table_count_only(self):
        r,row=self._header("13F-HR")
        self.opener.open.side_effect=[Response(COVER,FOLDER+"primary_doc.xml","application/xml"),Response(TABLE,FOLDER+"infotable.xml","text/xml")]
        result=self.client.preview_13f(cik=CIK,accession=ACC,form="13F-HR",header_receipt=r,normalized_header=row,cover_filename="primary_doc.xml",table_filename="infotable.xml")
        self.assertEqual(result["reported_entry_count"],2);self.assertEqual(result["filer_cik"],row["cik"]);self.assertNotIn("issuer_cik",result);self.assertNotIn("holdings",result);self.assertNotIn("111111111",str(result))
        self.assertEqual(len(result["transport_receipts"]),3)

    def test_13f_public_filer_cik_not_inferred_from_path_or_ticker(self):
        r,row=self._header("13F-HR")
        params=dict(cik=CIK,accession=ACC,form="13F-HR",header_receipt=r,
                    normalized_header=row,cover_filename="primary_doc.xml",table_filename="infotable.xml")
        for bad in [{**row,"cik":"0000123457"},{**row,"sec_meta":{**row["sec_meta"],"role":"issuer"}},{k:v for k,v in row.items() if k!="cik"}]:
            self.opener.reset_mock()
            with self.assertRaises(ValueError):
                self.client.preview_13f(**{**params,"normalized_header":bad})
            self.opener.open.assert_not_called()
        self.opener.open.side_effect=[Response(COVER.replace(b"0000123456",b"0000123457"),FOLDER+"primary_doc.xml","application/xml"),Response(TABLE,FOLDER+"infotable.xml","text/xml")]
        with self.assertRaises(ValueError):
            self.client.preview_13f(**params)

    def test_8k_header_one_request_exact_receipt_filing_only(self):
        for spec,row in zip(CURRENT_REPORT_FIXTURES["headers"],CURRENT_REPORT_FIXTURES["rows"]):
            with self.subTest(form=row["form"]):
                raw=spec["header_text"].encode("utf-8")
                self.opener.reset_mock()
                self.opener.open.side_effect=[Response(raw,spec["url"],"text/html",length=len(raw))]
                r=self.client.fetch_8k_header(cik=row["cik"],accession=row["accession"],form=row["form"])
                self.assertEqual(r.header_adapter_input(),spec)
                self.assertEqual(r.metadata()["sha256"],hashlib.sha256(raw).hexdigest())
                self.assertEqual(r.metadata()["size"],len(raw))
                p=self.client.preview_8k_header(cik=row["cik"],accession=row["accession"],form=row["form"],
                    header_receipt=r,normalized_header=row)
                self.assertEqual(self.opener.open.call_count,1)
                self.assertEqual(self.opener.open.call_args.args[0].full_url,spec["url"])
                self.assertEqual(self.opener.open.call_args.args[0].get_method(),"GET")
                self.assertEqual(p,{
                    "schema":"georadar.sec.8k.filing-header.v1","transport_preview":True,
                    "accession":row["accession"],"form":row["form"],"filer_cik":row["cik"],
                    "report_period":row["observed"],"filing_date":row["published"],
                    "actual_publication_timestamp":None,"amendment":row["form"].endswith("/A"),"amends_accession":None,
                    "coverage_complete":False,"transport_receipts":[r.metadata()]})
                self.assertNotIn("header_text",p)
                self.assertNotIn("MOCK-ONLY",str(p))

    def test_8k_header_invalid_selector_never_contacts(self):
        for bad in [{"form":"10-K"},{"form":"4"},{"form":"13F-HR"},{"accession":"../x"},{"cik":"0"},{"cik":"http://evil.invalid"}]:
            params=dict(cik=CIK,accession=ACC,form="8-K")
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                self.client.fetch_8k_header(**{**params,**bad})
        with self.assertRaises(ValueError):
            self.client.fetch_ownership_header(cik=CIK,accession=ACC,form="8-K")
        self.opener.open.assert_not_called()

    def test_8k_header_mismatched_receipt_or_normalized_row_no_fetch(self):
        spec,row=CURRENT_REPORT_FIXTURES["headers"][0],CURRENT_REPORT_FIXTURES["rows"][0]
        self.opener.open.side_effect=[Response(spec["header_text"].encode("utf-8"),spec["url"],"text/html")]
        r=self.client.fetch_8k_header(cik=row["cik"],accession=row["accession"],form=row["form"])
        params=dict(cik=row["cik"],accession=row["accession"],form=row["form"],header_receipt=r,normalized_header=row)
        cases=[
            {"header_receipt":dataclasses.replace(r)},
            {"form":"8-K/A"},{"accession":"0000999999-26-000004"},
            {"normalized_header":{**row,"cik":"0000123457"}},
            {"normalized_header":{**row,"url":row["url"]+"?other=1"}},
            {"normalized_header":{**row,"sec_meta":{**row["sec_meta"],"role":"issuer"}}},
            {"normalized_header":{**row,"sec_meta":{**row["sec_meta"],"retrieved_at":"2026-12-28T19:00:01.000Z"}}},
            {"normalized_header":{**row,"observed":"2026-11-09"}},
            {"normalized_header":{**row,"published":"2026-11-13"}},
        ]
        self.opener.reset_mock()
        for bad in cases:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                self.client.preview_8k_header(**{**params,**bad})
        self.opener.open.assert_not_called()

    def test_bad_receipt_or_header_and_xml_path_fail_before_fetch(self):
        r,row=self._header()
        cases=[
            {"header_receipt":dataclasses.replace(r)},
            {"normalized_header":{**row,"sec_meta":{**row["sec_meta"],"retrieved_at":"2026-12-28T19:00:01.000Z"}}},
            {"normalized_header":{**row,"sec_meta":None}},
            {"xml_filename":"../x.xml"},{"xml_filename":"https://evil.invalid/a.xml"},{"xml_filename":"x.xml?x=1"},
            {"form":"4/A"},
        ]
        for extra in cases:
            k=dict(cik=CIK,accession=ACC,form="4",header_receipt=r,normalized_header=row,xml_filename="ownership.xml");k.update(extra)
            self.opener.reset_mock()
            with self.subTest(extra=extra),self.assertRaises(ValueError):self.client.preview_form4(**k)
            self.opener.open.assert_not_called()

    def test_ownership_body_mismatch_rejected(self):
        r,row=self._header()
        raw=FORM4.replace(b"0000123456",b"0000123457")
        self.opener.open.side_effect=[Response(raw,FOLDER+"ownership.xml","text/xml")]
        with self.assertRaises(ValueError):self.client.preview_form4(cik=CIK,accession=ACC,form="4",header_receipt=r,normalized_header=row,xml_filename="ownership.xml")


class ContactValidator(unittest.TestCase):
    def test_missing_or_reserved_contact_fails_without_opener(self):
        for identity,contact,confirmed in [(None,None,False),("","",True),("unit test","test@example.invalid",True),("unit test","test@example.com",True),("unit test","not an email",True),("unit\nInject","x@example.invalid",True)]:
            with patch.object(t,"_opener") as op:
                with self.assertRaisesRegex(t.SecTransportError,"genuine-contact-required"):
                    t.SecClient(identity=identity,contact=contact,genuine_contact_confirmed=confirmed)
                op.assert_not_called()

if __name__=="__main__": unittest.main()
