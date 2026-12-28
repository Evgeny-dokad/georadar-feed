"""Synthetic SCR-01 cohort projection tests: no network or private data."""
import copy
import unittest
from collectors.scr01_cohort_preview import preview, SCREEN, HISTORY_SOURCE, VOLUME_BASIS

DAYS=["2026-12-22","2026-12-23","2026-12-24","2026-12-28"] # Dec25 holiday
NOW="2026-12-29T18:30:00Z"
MEMBER_TIME="2026-12-22T22:30:00Z"

def identity(t):
    return {"kind":"yahoo_chart_listing","symbol":t,"currency":"USD",
            "instrumentType":"EQUITY","exchangeTimezoneName":"America/New_York",
            "exchangeName":"NMS","fullExchangeName":"NasdaqGS"}

def member(t):
    return {"ticker":t,"mic":"XNAS","source_url":SCREEN,"origin":"screener",
            "source_sha256":"a"*64,"identity_received_at":MEMBER_TIME,"source_identity":identity(t)}

def snapshot(*names):
    return {"schema":"georadar.public-membership-preview.v1","universe":"SYNTHETIC",
            "membership_date":"2026-12-22","received_at":MEMBER_TIME,
            "coverage":{"unique_admitted":len(names),"market_denominator":None,"complete_market_verified":False},
            "members":[member(t) for t in names]}

def history(t):
    return {"schema":1,"ticker":t,"interval":"1d","complete":True,"source":HISTORY_SOURCE,
            "source_url":"https://finance.yahoo.com/quote/"+t+"/history/","mic":"XNAS","currency":"USD",
            "adjustment":"split-adjusted","volume_basis":VOLUME_BASIS,"live":False,
            "source_identity":identity(t),"updated_at":"2026-12-29T17:00:00Z",
            "coverage_from":DAYS[0],"coverage_to":DAYS[-1],
            "rows":[{"time":d,"bar_date":d,"open":10+i,"high":12+i,"low":9+i,"close":11+i,"volume":100+i} for i,d in enumerate(DAYS)]}

class CohortTest(unittest.TestCase):
    def run_case(self,s=None,days=None,h=None,now=NOW):
        return preview(snapshot("AAA","BBB") if s is None else s,DAYS if days is None else days,[history("AAA")] if h is None else h,now)

    def test_exact_terminal_shape_with_missing_price_membership_retained(self):
        out=self.run_case();b=out["breadth"]
        self.assertEqual(b["schema"],1)
        self.assertEqual(b["kind"],"closed_regular")
        self.assertEqual(b["adjustment"],"split-adjusted")
        self.assertEqual(b["members"],["AAA","BBB"])
        self.assertEqual(b["sessions"],DAYS)
        self.assertIn("sample only",b["source"])
        self.assertNotIn("Trader",b["source"])
        self.assertEqual(b["rows"],[{"ticker":"AAA","session_date":DAYS[-1],"kind":"closed_regular","closes":[11,12,13,14],"volume":103}])
        self.assertEqual(out["coverage"]["unknown_members"],["BBB"])
        self.assertIsNone(out["coverage"]["market_denominator"])
        self.assertFalse(out["coverage"]["complete_market_verified"])
        self.assertTrue(out["preview_only"])

    def test_reject_inferred_full_market(self):
        s=snapshot("AAA");s["coverage"]["market_denominator"]=7370
        with self.assertRaises(ValueError):self.run_case(s=s)
        s=snapshot("AAA");s["coverage"]["complete_market_verified"]=True
        with self.assertRaises(ValueError):self.run_case(s=s)
        s=snapshot("AAA");s["coverage"]["unique_admitted"]=2
        with self.assertRaises(ValueError):self.run_case(s=s)

    def test_duplicate_or_conflicting_member_refused(self):
        with self.assertRaises(ValueError):self.run_case(s=snapshot("AAA","AAA"))
        s=snapshot("AAA");s["members"][0]["mic"]="XNYS"
        with self.assertRaises(ValueError):self.run_case(s=s)
        s=snapshot("AAA");s["members"][0]["ticker"]="BRK/B"
        with self.assertRaises(ValueError):self.run_case(s=s)

    def test_malformed_provenance_refused(self):
        for key,value in [("source_url","https://invalid.example"),("source_sha256",""),("identity_received_at","2026-12-23T18:00:00Z"),("origin","unknown")]:
            s=snapshot("AAA");s["members"][0][key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.run_case(s=s)

    def test_lookahead_membership_refused(self):
        s=snapshot("AAA");s["membership_date"]="2026-12-29";s["received_at"]="2026-12-29T17:00:00Z"
        with self.assertRaises(ValueError):self.run_case(s=s)
        s=snapshot("AAA");s["received_at"]="2026-12-23T17:00:00Z"
        with self.assertRaises(ValueError):self.run_case(s=s)

    def test_calendar_gaps_holiday_future_and_today_refused(self):
        for days in ([DAYS[0],DAYS[2],DAYS[-1]],DAYS[:3]+["2026-12-25",DAYS[-1]],DAYS[::-1],DAYS+["2026-12-29"]):
            with self.subTest(days=days),self.assertRaises(ValueError):self.run_case(days=days)
        with self.assertRaises(ValueError):self.run_case(now="2026-12-28T23:00:00Z")
        with self.assertRaises(ValueError):self.run_case(days=["2028-01-03","2028-01-04"],now="2028-01-05T18:00:00Z")

    def test_no_guessing_history_basis_currency_identity_or_receipt(self):
        for key,value in [("adjustment","unknown"),("volume_basis","unknown"),("currency","EUR"),("mic","XNYS"),("updated_at","2026-12-30T18:00:00Z"),("live",True),("source_identity",{}),("complete",False),("schema",True)]:
            h=history("AAA");h[key]=value
            with self.subTest(key=key):
                out=self.run_case(h=[h])
                self.assertEqual(out["breadth"]["rows"],[])
                self.assertEqual(out["coverage"]["unknown_members"],["AAA","BBB"])

    def test_duplicate_conflicting_history_and_nonmember_ignored(self):
        a=history("AAA");b=copy.deepcopy(a);b["rows"][-1]["close"]=12
        out=self.run_case(h=[a,b,history("ZZZ")])
        self.assertEqual(out["breadth"]["rows"],[])
        self.assertEqual(out["coverage"]["reasons"]["duplicate-history"],1)
        self.assertEqual(out["coverage"]["ignored_history_documents"],1)

    def test_malformed_history_close_volume_or_gap_is_unknown(self):
        for change in ("nan","bool","volume","gap","wrongday","unsafe"):
            h=history("AAA")
            if change=="nan":h["rows"][-1]["close"]=float("nan")
            elif change=="bool":h["rows"][-1]["close"]=True
            elif change=="volume":h["rows"][-1]["volume"]=-1
            elif change=="gap":h["rows"].pop(1)
            elif change=="wrongday":h["rows"][-1]["bar_date"]="2026-12-24"
            else:h["rows"][-1]["volume"]=2**53
            with self.subTest(change=change):
                self.assertEqual(self.run_case(h=[h])["coverage"]["unknown_count"],2)

    def test_membership_and_history_inputs_unchanged(self):
        s=snapshot("AAA","BBB");h=[history("AAA")]
        saved=copy.deepcopy((s,h));self.run_case(s=s,h=h);self.assertEqual((s,h),saved)

if __name__=="__main__":unittest.main()
