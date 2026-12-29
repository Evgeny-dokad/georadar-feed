"""DATA-06 bounded mock transport; intentionally synthetic, never online."""
import json
import unittest
from datetime import datetime,timezone,timedelta
from unittest.mock import patch
from collectors.finra_short_interest import (preview,build_request,https_transport,PreviewError,ENDPOINT,FIELDS,PAGE_LIMIT,MAX_BYTES)

DAY="2026-12-15"; SYMBOL="DEMO"
NOW=datetime(2026,12,28,19,tzinfo=timezone.utc)
def bearer(): return "-".join(["synthetic","fixture","not","credential"])
def row(**edits):
    return dict(symbolCode=SYMBOL,settlementDate=DAY,marketClassCode="NNM",currentShortPositionQuantity=1234,
                accountingYearMonthNumber=20261215,issueName="Synthetic Example",revisionFlag=None,stockSplitFlag=None)|edits
def response(rows,offset=0,total=None,**edits):
    h={"Content-Type":"application/json","FINRA-api-request-id":"request-"+str(offset),"Record-Total":str(len(rows) if total is None else total),
       "Record-Offset":str(offset),"Record-Limit":str(PAGE_LIMIT),"Total-Records-On-Page":str(len(rows)),"Data-Version":"1"}
    h.update(edits)
    return (200,ENDPOINT,h,json.dumps(rows).encode())

class FinraPreviewTest(unittest.TestCase):
    def fixture(self,pages=None,**kw):
        p=iter(pages if pages is not None else [response([row()])]);calls=[]
        def fake(**args):
            calls.append(args)
            return next(p)
        opts=dict(bearer=bearer(),transport=fake,clock=lambda:NOW);opts.update(kw)
        return preview(SYMBOL,DAY,**opts),calls
    def test_production_endpoint_exact_payload_and_scope(self):
        r,calls=self.fixture()
        self.assertEqual(len(calls),1)
        x=calls[0];self.assertEqual(x["url"],ENDPOINT);self.assertEqual(x["payload"],build_request(SYMBOL,DAY))
        self.assertEqual(x["headers"]["Data-Version"],"1")
        self.assertEqual(x["payload"]["compareFilters"],[{"fieldName":"symbolCode","fieldValue":SYMBOL,"compareType":"EQUAL"},{"fieldName":"settlementDate","fieldValue":DAY,"compareType":"EQUAL"}])
        self.assertEqual(r["raw_response"],[row()]);self.assertEqual(r["transport"],"caller-supplied-unverified")
        self.assertEqual(r["settlement"],DAY);self.assertIsNone(r["publication"]);self.assertIsNone(r["mic"]);self.assertIsNone(r["listing"])
        self.assertIsNone(r["days_to_cover"]);self.assertIsNone(r["short_interest_pct"]);self.assertFalse(r["live"]);self.assertFalse(r["coverage_complete"])
        self.assertTrue(r["query_rows_complete"]);self.assertNotIn(bearer(),json.dumps(r))
    def test_empty_is_not_zero_interest(self):
        r,_=self.fixture([response([])])
        self.assertEqual(r["state"],"empty");self.assertEqual(r["raw_response"],[])
        self.assertIsNone(r["days_to_cover"])
    def test_zero_short_shares_preserved(self):
        r,_=self.fixture([response([row(currentShortPositionQuantity=0)])]);self.assertEqual(r["raw_response"][0]["currentShortPositionQuantity"],0)
    def test_pagination_short_page_advances_actual_count(self):
        # Exact filtered query only; output preserves distinct issues without MIC inference.
        r,calls=self.fixture([response([row()],total=2),response([row(issueName="Synthetic Example B",marketClassCode="OTHER")],offset=1,total=2)])
        self.assertEqual([x["payload"]["offset"] for x in calls],[0,1]);self.assertEqual(len(r["raw_response"]),2)
        self.assertEqual(r["receipts"][1]["offset"],1);self.assertIsNone(r["mic"])
    def test_receipt_hash_exact_and_clock(self):
        import hashlib
        page=response([row()]);cl=iter([NOW,NOW+timedelta(seconds=2)])
        r,_=self.fixture([page],clock=lambda:next(cl));self.assertEqual(r["receipts"][0]["sha256"],hashlib.sha256(page[3]).hexdigest())
        self.assertNotEqual(r["request_started_at"],r["retrieved_at"])
    def test_wrong_response_endpoint_mock_wrong_dataset_qa(self):
        for u in [ENDPOINT+"Mock",ENDPOINT.replace("consolidatedShortInterest","regShoDaily"),ENDPOINT.replace("api.finra.org","api-int.qa.finra.org"),ENDPOINT+"?x=1"]:
            status,_,h,b=response([row()])
            with self.assertRaisesRegex(PreviewError,"wrong-response-endpoint"):self.fixture([(status,u,h,b)])
    def test_non200_not_zero_or_retry(self):
        for status in [204,302,400,401,403,429,500]:
            with self.assertRaisesRegex(PreviewError,"no-admissible-http-response"):self.fixture([(status,ENDPOINT,{},b"")])
    def test_mock_marker_and_short_sale_volume_row_rejected(self):
        for edit in [dict(_synthetic=True),dict(shortSaleVolume=123),dict(dataset="consolidatedShortInterestMock")]:
            with self.assertRaisesRegex(PreviewError,"wrong-or-unknown-dataset-row"):self.fixture([response([row(**edit)])])
    def test_wrong_symbol_date_accounting_and_numeric(self):
        for edit in [dict(symbolCode="OTHER"),dict(settlementDate="2026-12-14"),dict(accountingYearMonthNumber=202612),dict(currentShortPositionQuantity=True),dict(currentShortPositionQuantity=-1),dict(currentShortPositionQuantity=2**53),dict(currentShortPositionQuantity="123")]:
            with self.assertRaises(PreviewError):self.fixture([response([row(**edit)])])
    def test_unknown_market_class_preserved_unmapped(self):
        r,_=self.fixture([response([row(marketClassCode="OTC")])])
        self.assertEqual(r["raw_response"][0]["marketClassCode"],"OTC");self.assertIsNone(r["mic"])
    def test_pagination_headers_required_and_counts(self):
        for edits in [{"Record-Offset":"1"},{"Total-Records-On-Page":"2"},{"Record-Total":"201"},{"Record-Limit":"0"},{"Data-Version":"2"},{"Content-Type":"text/plain"}]:
            with self.assertRaises(PreviewError): self.fixture([response([row()],**edits)])
        status,url,h,b=response([row()]);del h["Record-Total"]
        with self.assertRaisesRegex(PreviewError,"missing-or-invalid-pagination"):self.fixture([(status,url,h,b)])
    def test_duplicate_headers_case_insensitive(self):
        s,u,h,b=response([row()]);pairs=list(h.items())+[("record-total","1")]
        with self.assertRaisesRegex(PreviewError,"duplicate-header"):self.fixture([(s,u,pairs,b)])
    def test_changed_total_and_duplicate_issue_fail(self):
        with self.assertRaisesRegex(PreviewError,"pagination-mismatch"):self.fixture([response([row()],total=2),response([row(issueName="B")],offset=1,total=3)])
        with self.assertRaisesRegex(PreviewError,"duplicate-or-conflicting-issue"):self.fixture([response([row(),row(currentShortPositionQuantity=4321)])])
    def test_page_limit_and_truncated_page(self):
        pages=[response([row(issueName="Synthetic "+str(i))],offset=i,total=5) for i in range(4)]
        with self.assertRaisesRegex(PreviewError,"page-limit-reached"):self.fixture(pages)
        with self.assertRaisesRegex(PreviewError,"truncated-or-inconsistent-page"):self.fixture([response([],total=1)])
    def test_json_duplicate_keys_and_oversize(self):
        s,u,h,b=response([row()])
        for body in [b.replace(b'"symbolCode": "DEMO"',b'"symbolCode":"FAKE","symbolCode":"DEMO"'),b" "*(MAX_BYTES+1)]:
            with self.assertRaises(PreviewError):self.fixture([(s,u,h,body)])
    def test_clock_future_and_regression(self):
        with self.assertRaisesRegex(PreviewError,"future-settlement"): preview(SYMBOL,"2026-12-29",bearer=bearer(),transport=lambda **k:None,clock=lambda:NOW)
        cl=iter([NOW,NOW-timedelta(seconds=1)])
        with self.assertRaisesRegex(PreviewError,"clock-regression"):self.fixture([response([row()])],clock=lambda:next(cl))
    def test_credential_not_exposed_by_exception_or_echo(self):
        def fake(**kw):raise PreviewError("wrong "+bearer())
        with self.assertRaises(PreviewError) as cx: self.fixture(transport=fake)
        self.assertNotIn(bearer(),str(cx.exception))
        with self.assertRaisesRegex(PreviewError,"credential-echo-refused"):self.fixture([response([row(issueName=bearer())])])
    def test_missing_credential_no_transport(self):
        with self.assertRaisesRegex(PreviewError,"invalid-caller-transport-or-bearer"): self.fixture(bearer="")
    def test_https_transport_refuses_redirect_or_arbitrary_payload(self):
        with self.assertRaisesRegex(PreviewError,"wrong-endpoint"):https_transport(url=ENDPOINT+"Mock",headers={},payload={})
        with self.assertRaisesRegex(PreviewError,"invalid-request-headers"):https_transport(url=ENDPOINT,headers={},payload={})
        h={"Authorization":"Bearer "+bearer(),"Accept":"application/json","Content-Type":"application/json","Data-Version":"1"}
        p=build_request(SYMBOL,DAY);p["limit"]=5000
        with self.assertRaisesRegex(PreviewError,"invalid-request-payload"):https_transport(url=ENDPOINT,headers=h,payload=p)
    def test_https_transport_mock_opener_no_implicit_activation(self):
        class R:
            status=200
            headers={"Content-Type":"application/json"}
            def geturl(self):return ENDPOINT
            def read(self,n): self.n=n;return b"[]"
            def __enter__(self):return self
            def __exit__(self,*args):pass
        r=R()
        class Opener:
            def open(self,request,timeout):
                self.request=request;self.timeout=timeout;return r
        o=Opener();h={"Authorization":"Bearer "+bearer(),"Accept":"application/json","Content-Type":"application/json","Data-Version":"1"}
        with patch("collectors.finra_short_interest.build_opener",return_value=o) as factory:
            status,url,headers,b=https_transport(url=ENDPOINT,headers=h,payload=build_request(SYMBOL,DAY))
        self.assertEqual(status,200);self.assertEqual(o.request.full_url,ENDPOINT);self.assertEqual(o.request.get_method(),"POST");self.assertEqual(r.n,MAX_BYTES+1);self.assertEqual(o.timeout,10)
        self.assertEqual(len(factory.call_args.args),2)
if __name__=="__main__":unittest.main()
