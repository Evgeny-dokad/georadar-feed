"""DATA-10: offline linkage and terminal display-preview checks."""
import copy
import hashlib
import json
import unittest
from collectors.usaspending_award_detail import ROOT, preview_detail
from collectors.usaspending_recipient_link import preview_link
from test_usaspending_award_detail import fixture, ID, TS

CIK="0000000001"
UEI="TEST12345678"
SEC_DOC="https://www.sec.gov/Archives/edgar/data/1/000000000126000001/identity.htm"
SEC_SUB="https://data.sec.gov/submissions/CIK"+CIK+".json"
def digest(raw):return hashlib.sha256(raw).hexdigest()
def base_award():
    row=fixture()
    row["period_of_performance"]={"start_date":"2025-01-01","end_date":"2026-06-30",
        "last_modified_date":"2026-06-01 12:00:00","potential_end_date":"2027-01-01 00:00:00"}
    return row
def raw(row):return json.dumps(row).encode()
def args(row=None):
    award_raw=raw(base_award() if row is None else row)
    return award_raw,{"endpoint":ROOT+ID+"/","expected_award_id":ID,"received_at":TS,"now":TS}
def evidence(award_raw):
    doc=b"hypothetical proof of exact entity: UEI "+UEI.encode()+b" CIK "+CIK.encode()
    listing_raw=json.dumps({"cik":1,"tickers":["TEST"],"exchanges":["NYSE"]}).encode()
    proof={"kind":"explicit_uei_cik_same_legal_entity","verified":True,
           "relationship":"prime_award_recipient_is_issuer_legal_entity",
           "recipient_uei":UEI,"award_key":ID,"award_raw_sha256":digest(award_raw),
           "signed_date":"2025-01-01","issuer_cik":CIK,"url":SEC_DOC,"sha256":digest(doc),
           "received_at":TS,"identity_valid_from":"2024-01-01","identity_valid_to":"2026-12-26"}
    listing={"url":SEC_SUB,"received_at":TS,"sha256":digest(listing_raw),"ticker":"TEST"}
    return dict(link=proof,identity_raw=doc,listing=listing,listing_raw=listing_raw)
def linked(row=None,change=None):
    b,k=args(row);e=evidence(b)
    if change:change(e)
    return preview_link(b,**k,**e)

class TestRecipientLink(unittest.TestCase):
    def test_default_no_ticker_and_exact_distinct_amounts(self):
        b,k=args();p=preview_link(b,**k);a=p["award"];x=p["contract_preview"]
        self.assertEqual(a["civilian_scope"],{"awarding_agency_code":"088","funding_agency_code":"088",
            "psc_reported":"7510","recipient_scope":"prime_award_recipient"})
        self.assertEqual(a["period_of_performance_reported"],base_award()["period_of_performance"])
        self.assertEqual(x["t"],"")
        self.assertFalse(p["attribution"]["issuer_attribution_verified"])
        self.assertEqual(x["event_id"],ID)
        self.assertEqual(x["event_at"],"2025-01-01")
        self.assertIsNone(x["published_at"]);self.assertFalse(x["verified"])
        self.assertEqual(x["retrieved_at"],TS)
        self.assertEqual(x["received_at"],TS)
        self.assertIn("100.00 USD",x["amount"]);self.assertIn("250.00 USD",x["amount"])
        self.assertIn("-5.01 USD",x["amount"]);self.assertIn("не раскрыто",x["amount"])
        self.assertEqual(x["source_amounts"],a["source_amounts"])
        self.assertFalse(p["write_authorized"])

    def test_exact_synthetic_uei_cik_current_listing(self):
        p=linked();i=p["attribution"];x=p["contract_preview"]
        self.assertTrue(i["issuer_attribution_verified"])
        self.assertEqual((i["ticker"],i["issuer_cik"],x["t"]),("TEST",CIK,"TEST"))
        self.assertEqual(i["listing_received_at"],TS)
        self.assertEqual(i["identity_source_sha256"],digest(evidence(args()[0])["identity_raw"]))
        self.assertIn("not historical ticker",i["ticker_scope"])
        self.assertFalse(x["verified"]) # issuer proof is not contract fact verification
        self.assertEqual(x["issuer_attribution"],i)
        self.assertIsNone(x["published_at"])
        self.assertFalse(p["award"]["issuer_attribution_verified"])
        self.assertIsNone(p["award"]["ticker"])

    def test_name_parent_subsidiary_or_wrong_recipient_refused(self):
        for key,val in [("recipient_uei","OTHER1234567"),("relationship","parent_of_recipient"),
                        ("verified",False),("kind","fuzzy_name"),("issuer_cik","0000000002"),
                        ("award_key","OTHER"),("award_raw_sha256","0"*64)]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                linked(change=lambda e:e["link"].update({key:val}))
        row=base_award();row["recipient"]["recipient_uei"]=None
        with self.assertRaises(ValueError):linked(row)
        row=base_award();row["date_signed"]=None
        with self.assertRaises(ValueError):linked(row)

    def test_independent_raw_receipts_and_direct_explicit_tokens(self):
        for key,val in [("sha256","0"*64),("url","https://www.sec.gov/Archives/edgar/data/2/000000000126000001/identity.htm"),
                        ("received_at","2026-12-27T16:00:00Z")]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                linked(change=lambda e:e["link"].update({key:val}))
        for raw_doc in (b"same name only",b"UEI TEST12345678",b"CIK 0000000001"):
            def mutate(e):
                e["identity_raw"]=raw_doc;e["link"]["sha256"]=digest(raw_doc)
            with self.assertRaises(ValueError):linked(change=mutate)
        with self.assertRaises(ValueError):linked(change=lambda e:e.update(identity_raw=None))

    def test_listing_not_fuzzy_or_multiple_classes(self):
        for doc in [{"cik":2,"tickers":["TEST"],"exchanges":["NYSE"]},
                    {"cik":1,"tickers":["TEST","OTHER"],"exchanges":["NYSE","Nasdaq"]},
                    {"cik":1,"tickers":[],"exchanges":[]},
                    {"cik":1,"tickers":["TEST"],"exchanges":["OTC"]},
                    {"cik":1,"tickers":["OTHER"],"exchanges":["NYSE"]}]:
            def mutate(e):
                e["listing_raw"]=raw(doc);e["listing"]["sha256"]=digest(e["listing_raw"])
            with self.assertRaises(ValueError): linked(change=mutate)
        with self.assertRaises(ValueError):linked(change=lambda e:e["listing"].update(url="https://data.sec.gov/submissions/CIK0000000002.json"))
        with self.assertRaises(ValueError):linked(change=lambda e:e["listing"].update(sha256="0"*64))

    def test_continuity_both_signature_and_current_listing(self):
        for field,value in [("identity_valid_from","2025-01-02"),("identity_valid_to","2026-12-25"),
                            ("identity_valid_to","2026-12-27"),("signed_date","2025-01-02")]:
            with self.subTest(field=field),self.assertRaises(ValueError):
                linked(change=lambda e:e["link"].update({field:value}))

    def test_period_preserved_or_not_invented(self):
        b,k=args(fixture());p=preview_link(b,**k)
        self.assertIsNone(p["award"]["period_of_performance_reported"])
        self.assertIsNone(p["contract_preview"]["period_of_performance_reported"])
        for key,val in [("end_date","2024-12-31"),("potential_end_date","2026-06-29"),
                        ("last_modified_date","2027-01-01"),("start_date","2025-01-01 01:00:00")]:
            row=base_award();row["period_of_performance"][key]=val;b,k=args(row)
            with self.subTest(key=key),self.assertRaises(ValueError):preview_link(b,**k)

    def test_no_outside_scope_or_explicit_synthetic_marker(self):
        row=base_award();row["awarding_agency"]["toptier_agency"]["code"]="999"
        with self.assertRaises(ValueError):linked(row)
        row=base_award();row["latest_transaction_contract_data"]["product_or_service_code"]="9999"
        with self.assertRaises(ValueError):linked(row)
        row=base_award();row["_synthetic"]=True
        with self.assertRaises(ValueError):linked(row)
        with self.assertRaises(ValueError):linked(change=lambda e:e["link"].update(_demo=True))

if __name__=="__main__":unittest.main()
