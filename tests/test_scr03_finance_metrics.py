import copy
import unittest
from datetime import datetime, timezone
from collectors import scr03_finance_metrics as m

NOW=datetime(2026,12,28,19,0,tzinfo=timezone.utc)
CIK="0000000001"
ACC="0000000001-26-000001"
FACTS="https://data.sec.gov/api/xbrl/companyfacts/CIK"+CIK+".json"
SUB="https://data.sec.gov/submissions/CIK"+CIK+".json"
FILE="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/report.htm"
RECEIPT="2026-11-12T12:00:00Z"
PUB="2026-11-11T20:00:00Z"

def inputs(concept="Revenues", value="1000000", start="2026-07-01", end="2026-09-30",
           metric="revenue", scope="consolidated_total_revenue", basis="quarter"):
    fact=dict(issuer_cik=CIK, accession=ACC, form="10-Q", amendment=False,
              amends_accession=None,taxonomy="us-gaap",concept=concept,unit="USD",value_decimal=value,
              observation_start=start,observation_end=end,filing_report_period="2026-09-30",
              filing_date="2026-11-11",actual_publication_timestamp=None,acceptance_timestamp=None,
              publication_basis="SEC filing date, not publication instant",ticker=None)
    packet=dict(schema=m.SCHEMA,source="SEC EDGAR",issuer_cik=CIK,coverage_complete=False,
                companyfacts_receipt=dict(url=FACTS,received_at=RECEIPT,sha256="1"*64),
                submissions_receipt=dict(url=SUB,received_at=RECEIPT,sha256="2"*64),rows=[fact])
    binding=dict(kind="issuer_binding",verified=True,issuer_cik=CIK,scope="unique_current_us_equity_ticker",
                 ticker="TEST",url=SUB,received_at=RECEIPT,sha256="2"*64)
    publication=dict(kind="actual_public_dissemination",verified=True,issuer_cik=CIK,accession=ACC,
                     event_basis="actual_publication_not_acceptance_or_filing_date",publication_timestamp=PUB,
                     url="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/dissemination.xml",
                     received_at=RECEIPT,sha256="3"*64)
    ctx=dict(kind="consolidated_filing_context",verified=True,issuer_cik=CIK,accession=ACC,
             taxonomy="us-gaap",concept=concept,unit="USD",observation_start=start,observation_end=end,
             metric=metric,metric_scope=scope,basis=basis,url=FILE,received_at=RECEIPT,sha256="4"*64)
    return packet,dict(binding=binding,publication=publication,contexts=[ctx],now=NOW)

def run(inputs_pair):
    return m.map_metrics(inputs_pair[0],**inputs_pair[1])

class TestSCR03(unittest.TestCase):
    def test_exact_terminal_rows(self):
        out=run(inputs())
        self.assertEqual((out["ticker"],out["cik"]),("TEST",CIK))
        row=out["finance"]["metrics"][0]
        self.assertEqual((row["metric"],row["value"],row["unit"],row["currency"],
                          row["accounting"],row["basis"]),("revenue",1000000,"money","USD","us_gaap","quarter"))
        self.assertEqual((row["period_start"],row["period_end"]),("2026-07-01","2026-09-30"))
        self.assertEqual(row["published_at"],"2026-11-11")
        self.assertEqual(row["publication_timestamp"],PUB)
        self.assertEqual(row["retrieved_at"],RECEIPT)
        self.assertTrue(row["reported"])
        self.assertNotIn("source_at",row)
        self.assertNotIn("source_at_kind",row)
        self.assertNotIn("price_date",row)
        self.assertNotIn("ps",row)

    def test_supported_metrics_negative_ocf_cash_capex(self):
        for concept,value,metric,scope in [
            ("GrossProfit","-42","gross_profit","consolidated_gross_profit"),
            ("NetCashProvidedByUsedInOperatingActivities","-20","operating_cash_flow","consolidated_operating_cash_flow"),
            ("PaymentsToAcquirePropertyPlantAndEquipment","32","capex","consolidated_capex_positive_outflow")]:
            with self.subTest(metric=metric):
                self.assertEqual(run(inputs(concept,value,metric=metric,scope=scope))["finance"]["metrics"][0]["metric"],metric)
        cash=run(inputs("CashAndCashEquivalentsAtCarryingValue","123",start=None,metric="cash",
                        scope="consolidated_cash_and_equivalents",basis="point_in_time"))["finance"]["metrics"][0]
        self.assertNotIn("period_start",cash)

    def test_no_publication_or_issuer_evidence(self):
        for key in ["binding","publication","contexts"]:
            p,k=inputs();k[key]=None
            with self.assertRaises(ValueError): run((p,k))
        p,k=inputs();k["publication"]["event_basis"]="acceptance"
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["publication"]["sha256"]=p["submissions_receipt"]["sha256"]
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["binding"]["sha256"]="5"*64
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["binding"]["issuer_cik"]="0000000002"
        with self.assertRaises(ValueError):run((p,k))

    def test_wrong_unit_taxonomy_accession_and_source(self):
        for key,val in [("unit","EUR"),("taxonomy","ifrs-full"),("amendment",True),
                        ("form","10-Q/A"),("concept","EarningsPerShareBasic"),("ticker","TEST"),
                        ("actual_publication_timestamp",PUB)]:
            p,k=inputs();p["rows"][0][key]=val
            with self.subTest(key=key),self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["contexts"][0]["url"]="https://example.com/x"
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["publication"]["accession"]="0000000001-26-000002"
        with self.assertRaises(ValueError):run((p,k))

    def test_period_and_scope_refusals(self):
        for start,basis in [("2026-01-01","quarter"),("2026-07-01","annual"),
                            ("2026-07-01","ttm"),(None,"quarter")]:
            with self.subTest(basis=basis),self.assertRaises(ValueError):run(inputs(start=start,basis=basis))
        p,k=inputs();k["contexts"][0]["metric_scope"]="product_revenue"
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["contexts"][0]["observation_end"]="2026-09-29"
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["contexts"][0]["basis"]="point_in_time"
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();p["rows"]*=2;k["contexts"]*=2
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["contexts"][0]["verified"]=False
        with self.assertRaises(ValueError):run((p,k))

    def test_exact_js_numeric_and_sign(self):
        for val in ["9007199254740992","0.1","NaN","1e3","-1"]:
            with self.subTest(val=val),self.assertRaises(ValueError):run(inputs(value=val))
        self.assertEqual(run(inputs(value="0.125"))["finance"]["metrics"][0]["value"],0.125)
        self.assertEqual(run(inputs(value="9007199254740991"))["finance"]["metrics"][0]["value"],9007199254740991)
        with self.assertRaises(ValueError):
            run(inputs("PaymentsToAcquirePropertyPlantAndEquipment","-1",metric="capex",scope="consolidated_capex_positive_outflow"))

    def test_clock_conflicts(self):
        for value in ["2026-11-13T12:00:00Z","2026-11-11","2027-01-01T00:00:00Z"]:
            p,k=inputs();k["publication"]["publication_timestamp"]=value
            with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["contexts"][0]["received_at"]="2026-11-10T00:00:00Z"
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["binding"]["received_at"]="2026-11-12T12:00:01Z"
        with self.assertRaises(ValueError):run((p,k))

    def test_explicit_demo_refused(self):
        p,k=inputs();p["rows"][0]["_synthetic"]=True
        with self.assertRaises(ValueError):run((p,k))
        p,k=inputs();k["publication"]["_demo"]=True
        with self.assertRaises(ValueError):run((p,k))

    def test_no_mutation_and_no_partial_if_conflict(self):
        pair=inputs();before=copy.deepcopy(pair)
        run(pair);self.assertEqual(pair,before)
        p,k=pair;p["rows"].append({**p["rows"][0],"value_decimal":"2"})
        k["contexts"].append(k["contexts"][0])
        with self.assertRaises(ValueError):run((p,k))

if __name__=="__main__":
    unittest.main()
