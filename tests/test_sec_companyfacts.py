import copy, json, unittest
from datetime import datetime, timezone
from collectors.sec_companyfacts import normalize

# Synthetic schema fixtures, not actual facts or source receipts.
CIK="0000123456"
ACC="0000999999-26-000001"  # filing agent prefix is not issuer CIK
OTHER="0000999999-25-000009"
NOW=datetime(2026,12,28,21,tzinfo=timezone.utc)
def fixture():
    row={"start":"2025-01-01","end":"2025-12-31","val":9007199254740993,
         "accn":ACC,"form":"10-K/A","filed":"2026-03-05","fy":2025,"fp":"FY","frame":"CY2025"}
    company={"cik":123456,"entityName":"Synthetic Company","facts":{"us-gaap":{"Revenue":{"units":{"USD":[row],"CAD":[dict(row,val=12)]}}}}}
    recent={"accessionNumber":[ACC],"filingDate":["2026-03-05"],"reportDate":["2025-12-31"],"form":["10-K/A"]}
    return company,{"cik":CIK,"filings":{"recent":recent}}
class SecCompanyFacts(unittest.TestCase):
    def run_case(self, c=None, s=None, **kw):
        C,S=fixture()
        c=C if c is None else c
        s=S if s is None else s
        opts=dict(cik=CIK,taxonomy="us-gaap",concept="Revenue",unit="USD",accession=ACC,
          company_url=f"https://data.sec.gov/api/xbrl/companyfacts/CIK{CIK}.json",
          submissions_url=f"https://data.sec.gov/submissions/CIK{CIK}.json",
          company_received_at="2026-12-28T19:00:00Z",submissions_received_at="2026-12-28T19:00:01Z",now=NOW)
        opts.update(kw)
        def raw(x): return x if isinstance(x, bytes) else json.dumps(x).encode()
        return normalize(raw(c),raw(s),**opts)
    def test_selected_fact_preserves_precision_and_amendment(self):
        result=self.run_case()
        row=result["rows"][0]
        self.assertEqual(row["value_decimal"],"9007199254740993")
        self.assertEqual(row["issuer_cik"],CIK)
        self.assertEqual(row["accession"],ACC)
        self.assertEqual(row["filing_date"],"2026-03-05")
        self.assertEqual(row["observation_end"],"2025-12-31")
        self.assertTrue(row["amendment"])
        self.assertIsNone(row["amends_accession"])
        self.assertIsNone(row["actual_publication_timestamp"])
        self.assertIsNone(row["ticker"])
        self.assertFalse(result["coverage_complete"])
    def test_unit_explicit(self):
        self.assertEqual(self.run_case(unit="CAD")["rows"][0]["value_decimal"],"12")
        with self.assertRaises(ValueError): self.run_case(unit="EUR")
    def test_old_unselected_filing_does_not_fail_or_join(self):
        c,s=fixture()
        rows=c["facts"]["us-gaap"]["Revenue"]["units"]["USD"]
        rows.append(dict(rows[0],accn=OTHER,val=3))
        self.assertEqual(len(self.run_case(c,s)["rows"]),1)
        with self.assertRaises(ValueError): self.run_case(c,s,accession=OTHER)
    def test_comparative_period_is_not_filing_period(self):
        c,s=fixture()
        row=c["facts"]["us-gaap"]["Revenue"]["units"]["USD"][0]
        row.update(start="2024-01-01",end="2024-12-31")
        r=self.run_case(c,s)["rows"][0]
        self.assertEqual(r["observation_end"],"2024-12-31")
        self.assertEqual(r["filing_report_period"],"2025-12-31")
    def test_instant_fact(self):
        c,s=fixture()
        del c["facts"]["us-gaap"]["Revenue"]["units"]["USD"][0]["start"]
        self.assertIsNone(self.run_case(c,s)["rows"][0]["observation_start"])
    def test_reject_wrong_cik(self):
        c,s=fixture(); s["cik"]="987654"
        with self.assertRaises(ValueError): self.run_case(c,s)
    def test_reject_spoofed_url(self):
        with self.assertRaises(ValueError): self.run_case(company_url="https://example.com/data.json")
    def test_reject_future_receipt(self):
        with self.assertRaises(ValueError): self.run_case(company_received_at="2026-12-29T00:00:00Z")
    def test_reject_mismatched_filing_date_and_form(self):
        for key, val in [("filed","2026-03-04"),("form","10-Q")]:
            c,s=fixture(); c["facts"]["us-gaap"]["Revenue"]["units"]["USD"][0][key]=val
            with self.assertRaises(ValueError): self.run_case(c,s)
    def test_reject_conflicting_duplicate(self):
        c,s=fixture(); rows=c["facts"]["us-gaap"]["Revenue"]["units"]["USD"]
        rows.append(dict(rows[0],val=4))
        with self.assertRaises(ValueError): self.run_case(c,s)
    def test_identical_duplicate_collapses(self):
        c,s=fixture(); rows=c["facts"]["us-gaap"]["Revenue"]["units"]["USD"]
        rows.append(dict(rows[0]))
        self.assertEqual(len(self.run_case(c,s)["rows"]),1)
    def test_reject_invalid_observation(self):
        c,s=fixture(); c["facts"]["us-gaap"]["Revenue"]["units"]["USD"][0]["end"]="2026-12-31"
        with self.assertRaises(ValueError): self.run_case(c,s)
    def test_reject_invalid_number(self):
        for val in ("10",True,None,float("nan")):
            c,s=fixture(); c["facts"]["us-gaap"]["Revenue"]["units"]["USD"][0]["val"]=val
            with self.assertRaises(ValueError): self.run_case(c,s)
    def test_reject_duplicate_json_keys(self):
        c,s=fixture()
        raw=json.dumps(c).replace('"cik": 123456','"cik": 123456, "cik": 123456').encode()
        with self.assertRaises(ValueError): self.run_case(raw,s)
    def test_reject_truncated_columns(self):
        c,s=fixture(); s["filings"]["recent"]["form"]=[]
        with self.assertRaises(ValueError): self.run_case(c,s)
    def test_fraction_preserved_without_float_coercion(self):
        c,s=fixture()
        raw=json.dumps(c).replace("9007199254740993","1234567890.1234567890123456789").encode()
        self.assertEqual(self.run_case(raw,s)["rows"][0]["value_decimal"],"1234567890.1234567890123456789")
if __name__ == "__main__": unittest.main()
