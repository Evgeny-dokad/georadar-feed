import copy
import json
import unittest
from collectors.usaspending_award_detail import ROOT, preview_detail

ID = "CONT_AWD_TEST123_8800_-NONE-_-NONE-"
TS = "2026-12-26T16:00:00Z"
def fixture():
    agency = {"toptier_agency":{"code":"088","name":"National Archives and Records Administration"}}
    return {"category":"contract","type":"A","piid":"TEST123","generated_unique_award_id":ID,"id":123,
            "awarding_agency":copy.deepcopy(agency),"funding_agency":copy.deepcopy(agency),
            "latest_transaction_contract_data":{"product_or_service_code":"7510"},
            "recipient":{"recipient_name":"Synthetic office supplier","recipient_uei":"TEST12345678"},
            "date_signed":"2025-01-01","base_exercised_options":100,"base_and_all_options":250,
            "total_obligation":-5.01,"total_outlay":None}

class DetailTest(unittest.TestCase):
    def preview(self, row, **kwargs):
        args = {"endpoint":ROOT+ID+"/","expected_award_id":ID,"received_at":TS,"now":TS}
        args.update(kwargs)
        return preview_detail(json.dumps(row).encode(), **args)
    def test_amounts(self):
        p = self.preview(fixture())
        self.assertEqual(p["source_amounts"],{"base_exercised_options":"100.00","base_and_all_options":"250.00","total_obligation":"-5.01","total_outlay":None})
        self.assertFalse(p["issuer_attribution_verified"])
        self.assertFalse(p["write_authorized"])
        self.assertIsNone(p["ticker"])
        self.assertIsNone(p["publication_date"])
    def test_source_binding(self):
        with self.assertRaises(ValueError):
            self.preview(fixture(),endpoint=ROOT+ID+"/?x=1")
    def test_identity(self):
        r=fixture();r["piid"]="OTHER"
        with self.assertRaises(ValueError): self.preview(r)
    def test_scope(self):
        for key in ("awarding_agency","funding_agency"):
            r=fixture();r[key]["toptier_agency"]["code"]="999"
            with self.assertRaises(ValueError): self.preview(r)
        r=fixture();r["latest_transaction_contract_data"]["product_or_service_code"]="9999"
        with self.assertRaises(ValueError): self.preview(r)
    def test_invalid_receipt(self):
        with self.assertRaises(ValueError): self.preview(fixture(),received_at="2026-12-27T00:00:00Z")
    def test_wrong_type(self):
        r=fixture();r["category"]="idv"
        with self.assertRaises(ValueError): self.preview(r)
    def test_malformed_amount(self):
        for amount in (True,"123.00",0.001,float("nan"),None):
            r=fixture();r["total_obligation"]=amount
            with self.assertRaises(ValueError): self.preview(r)
    def test_duplicate(self):
        raw=json.dumps(fixture()).replace('"id": 123','"id": 123, "id": 456').encode()
        with self.assertRaises(ValueError):
            preview_detail(raw,endpoint=ROOT+ID+"/",expected_award_id=ID,received_at=TS,now=TS)
    def test_zero_not_missing(self):
        r=fixture();r["total_outlay"]=0
        self.assertEqual(self.preview(r)["source_amounts"]["total_outlay"],"0.00")

if __name__ == "__main__":
    unittest.main()
