import json, unittest
from collectors.usaspending_contract import ENDPOINT, preview_awards

NOW="2026-12-24T22:40:00Z"
def row(**x):
    return {**{"internal_id":101,"Award ID":"SYN123","Recipient Name":"Synthetic Office Inc.",
                 "Start Date":"2026-11-30","End Date":"2027-05-01","Award Amount":1234.50,
                 "Awarding Agency":"Synthetic Archives","Awarding Sub Agency":"Synthetic Office",
                 "Award Type":None,"generated_internal_id":"CONT_AWD_SYN123_0001_-NONE-"},**x}
def call(rows,**env):
    raw=json.dumps({"spending_level":"awards","limit":100,"results":rows,"page_metadata":{"page":1,"hasNext":True},**env}).encode()
    return preview_awards(raw,endpoint=ENDPOINT,received_at=NOW,now=NOW)
class Tests(unittest.TestCase):
    def test_source_receipt_and_no_invented_fields(self):
        v=call([row()]); a=v["contracts"][0]
        self.assertEqual(a["event_id"],"usaspending:CONT_AWD_SYN123_0001_-NONE-")
        self.assertEqual(a["t"],""); self.assertFalse(a["verified"])
        self.assertEqual(a["status"],"statement"); self.assertEqual(a["at_basis"],"period_start_date")
        self.assertEqual(a["award_amount_reported_usd"],"1234.50")
        self.assertEqual(a["url"],"https://www.usaspending.gov/award/CONT_AWD_SYN123_0001_-NONE-")
        for k in ("obligated_usd","potential_ceiling_usd","paid_usd"):self.assertIsNone(a[k])
        for k in ("published_at","event_at","event_status_at","updated_at"):self.assertNotIn(k,a)
        self.assertTrue(v["evidence"]["has_next"]);self.assertFalse(v["evidence"]["full_coverage_verified"])
        self.assertFalse(v["evidence"]["write_authorized"])
    def test_amount_zero_negative_missing_currency(self):
        for value,expected in [(0,"0.00"),(-5.25,"-5.25"),(None,None)]:
            self.assertEqual(call([row(**{"Award Amount":value})])["contracts"][0]["award_amount_reported_usd"],expected)
        for value in ("4",True,1.234,90000000000001):
            self.assertFalse(call([row(**{"Award Amount":value})])["contracts"])
    def test_identity_and_dates(self):
        for patch in [{"generated_internal_id":"ASST_AWD_SYN123_0001"},{"generated_internal_id":"CONT_AWD_SYN123_../_"},
                      {"Award ID":"OTHER"},{"internal_id":True},{"Start Date":"2026-02-30"},
                      {"Start Date":"2027-01-01"},{"End Date":"2026-01-01"},{"Recipient Name":"<x>"}]:
            self.assertFalse(call([row(**patch)])["contracts"],patch)
    def test_dedupe_and_revision_conflict(self):
        self.assertEqual(call([row(),row()])["evidence"]["duplicates"],1)
        v=call([row(),row(**{"Award Amount":5}),row()])
        self.assertEqual(v["evidence"]["conflicting_awards"],1)
        self.assertFalse(v["contracts"])
        for rows in ([row(),row(**{"Award Amount":True})],[row(**{"Award Amount":True}),row()]):
            v=call(rows); self.assertFalse(v["contracts"]);self.assertEqual(v["evidence"]["conflicting_awards"],1)
        # Same displayed PIID, distinct portal award ID: don't merge.
        v=call([row(),row(internal_id=102,generated_internal_id="CONT_AWD_SYN123_0002_-NONE-")])
        self.assertEqual(len(v["contracts"]),2)
    def test_source_and_bounds(self):
        for env in [{"spending_level":"transactions"},{"limit":True},{"limit":101},{"page_metadata":{"page":1,"hasNext":"false"}}]:
            with self.assertRaises(ValueError):call([row()],**env)
        raw=json.dumps({"spending_level":"awards","limit":1,"results":[],"page_metadata":{"page":1,"hasNext":False}}).encode()
        for endpoint,received in [("https://evil.invalid/api",NOW),(ENDPOINT,"2027-01-01T00:00:00Z")]:
            with self.assertRaises(ValueError):preview_awards(raw,endpoint=endpoint,received_at=received,now=NOW)
        with self.assertRaises(ValueError):preview_awards(b'{"spending_level":"awards","spending_level":"transactions"}',endpoint=ENDPOINT,received_at=NOW,now=NOW)
    def test_empty_page_is_not_absence(self):
        v=call([],page_metadata={"page":1,"hasNext":False})
        self.assertFalse(v["evidence"]["full_coverage_verified"])
        self.assertFalse(v["contracts"])
if __name__=="__main__":unittest.main()
