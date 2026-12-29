import copy
import json
import unittest
from collectors.instrument_registry import preview, SEC_URL

NOW = "2026-12-28T19:30:00Z"
REC = "2026-12-28T19:00:00Z"
DAY = "2026-12-28"

def sec(*rows):
    return json.dumps({"fields":["cik","name","ticker","exchange"],"data":rows}).encode()

def quote(t="COST"):
    url = "https://finance.yahoo.com/quote/" + t
    src = "Yahoo Finance (batch, delayed)"
    return {"t":t,"kind":"current","bar_date":DAY,"source_at":DAY,
            "source_at_kind":"bar_date","received_at":REC,"mic":"XNAS",
            "currency":"USD","exchange":"NASDAQ","src":src,"url":url,
            "source_identity":{"kind":"yahoo_chart_listing","symbol":t,
                "currency":"USD","exchangeName":"NMS","fullExchangeName":"NasdaqGS",
                "exchangeTimezoneName":"America/New_York","instrumentType":"EQUITY"},
            "identity":{"ticker":t,"currency":"USD","mic":"XNAS","src":src,
                 "url":url,"as_of":DAY,"verified":True}}

class AssociationPreview(unittest.TestCase):
    def run_preview(self, rows=None, q=None):
        return preview(sec(*([ [909832,"Example","COST","Nasdaq"] ] if rows is None else rows)),
                       SEC_URL, REC, {"COST":quote() if q is None else q}, NOW)

    def test_candidate_only(self):
        result = self.run_preview()
        row = result["rows"][0]
        self.assertEqual((row["ticker"],row["mic"],row["cik"],row["type"]),("COST","XNAS","0000909832","equity"))
        self.assertEqual(row["state"],"candidate_only")
        self.assertNotIn("instrument_id",row)
        self.assertNotIn("verified",row)
        self.assertNotIn("valid_from",row)
        self.assertEqual(len(result["sec_sha256"]),64)

    def test_same_cik_not_same_instrument(self):
        a = preview(sec([1,"Example","CLASSA","Nasdaq"],[1,"Example","CLASSB","Nasdaq"]),
                    SEC_URL, REC, {t:quote(t) for t in ("CLASSA","CLASSB")}, NOW)
        self.assertEqual(len(a["rows"]),2)
        self.assertNotIn("instrument_id",a["rows"][0])

    def test_cik_reuse_and_venue_conflict(self):
        for rows in (
            [[909832,"Example","COST","Nasdaq"],[12,"Other","COST","Nasdaq"]],
            [[909832,"Example","COST","Nasdaq"],[909832,"Example","COST","NYSE"]],
            [[909832,"Example","COST","Nasdaq"],[None,"Example","COST","Nasdaq"]],
        ):
            with self.subTest(rows=rows):
                self.assertEqual(self.run_preview(rows)["skipped"],{"ambiguous-sec":1})

    def test_exact_duplicate_is_not_ambiguity(self):
        r=[909832,"Example","COST","Nasdaq"]
        self.assertEqual(len(self.run_preview([r,r])["rows"]),1)

    def test_no_cik_or_venue(self):
        for row in ([None,"Example","COST","Nasdaq"],[909832,"Example","COST","OTC"],[909832,"Example","COST","NYSE"]):
            self.assertEqual(self.run_preview([row])["skipped"],{"sec-listing-conflict":1})

    def test_no_alias_mapping(self):
        self.assertEqual(self.run_preview([[909832,"Example","COST.A","Nasdaq"]])["skipped"],{"missing-cik":1})

    def test_wrong_instrument_type(self):
        q=quote();q["source_identity"]["instrumentType"]="ETF"
        self.assertEqual(self.run_preview(q=q)["skipped"],{"unsupported-listing":1})

    def test_metadata_and_envelope_mismatch(self):
        for key,value in (("mic","XNYS"),("currency","EUR"),("verified",False),("as_of","2026-12-27")):
            q=quote();q["identity"][key]=value
            self.assertEqual(self.run_preview(q=q)["skipped"],{"listing-conflict":1})
        q=quote();q["source_identity"]["symbol"]="OTHER"
        self.assertEqual(self.run_preview(q=q)["skipped"],{"unsupported-listing":1})

    def test_stale_and_future(self):
        q=quote();q["received_at"]="2026-12-27T19:00:00Z"
        self.assertEqual(self.run_preview(q=q)["skipped"],{"receipt":1})
        q=quote();q["received_at"]="2026-12-28T19:31:00Z"
        self.assertEqual(self.run_preview(q=q)["skipped"],{"receipt":1})
        q=quote();q["kind"]="retained"
        self.assertEqual(self.run_preview(q=q)["skipped"],{"not-current":1})

    def test_snapshot_bad_source_or_dates(self):
        raw=sec([909832,"Example","COST","Nasdaq"])
        for url,received in (("https://example.invalid",REC),(SEC_URL,"2026-12-27T19:00:00Z"),(SEC_URL,"2026-12-28T19:31:00Z"),(SEC_URL,"2026-12-28T19:00:00")):
            with self.assertRaises(ValueError):
                preview(raw,url,received,{"COST":quote()},NOW)

    def test_malformed_payload(self):
        for raw in (b'{"fields":[],"data":[]}',b'{"fields":[],"fields":[],"data":[]}',sec([1,"too short"])):
            with self.assertRaises(ValueError):
                preview(raw,SEC_URL,REC,{"COST":quote()},NOW)

if __name__ == "__main__":
    unittest.main()
