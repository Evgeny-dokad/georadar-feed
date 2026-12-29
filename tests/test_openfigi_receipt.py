import copy
import hashlib
import json
import pathlib
import unittest

from collectors import openfigi_receipt as f
from collectors import instrument_registry_assembly as assembly
from collectors.instrument_registry import SEC_URL

FIX = pathlib.Path(__file__).parent / "fixtures" / "openfigi_generic_20261229"
REQ = (FIX / "request.json").read_bytes()
RESP = (FIX / "response.json").read_bytes()
META = json.loads((FIX / "meta.json").read_text())
NOW = META["received_at"]  # historical receipt replay, never present-day proof


def raw(x):
    return json.dumps(x, separators=(",", ":"), allow_nan=False).encode()


def pin(r, b):
    return {**META, "request_sha256": hashlib.sha256(r).hexdigest(),
            "response_sha256": hashlib.sha256(b).hexdigest()}


def run(r=REQ, b=RESP, mode="synthetic", now=NOW, **meta):
    return f.preview(r, b, {**pin(r, b), **meta}, now, mode)


class ReceiptTests(unittest.TestCase):
    def blocked(self, out, code=None):
        self.assertEqual(out["state"], "blocked")
        self.assertEqual(out["rows"], [])
        self.assertFalse(out["registry_admission"])
        self.assertFalse(out["write_enabled"])
        if code is not None:
            self.assertEqual(out["code"], code)

    def test_actual_generic_receipt_pinned_only(self):
        self.assertEqual(hashlib.sha256(REQ).hexdigest(), META["request_sha256"])
        self.assertEqual(hashlib.sha256(RESP).hexdigest(), META["response_sha256"])
        out = f.preview(REQ, RESP, META, NOW, "caller-receipt")
        self.assertEqual(out["state"], "candidate-only-preview")
        self.assertEqual(out["skipped"], {"no-result": 1})
        self.assertEqual(len(out["rows"]), 1)
        row = out["rows"][0]
        self.assertEqual((row["ticker"], row["requested_mic"], row["requested_currency"]), ("KO", "XNYS", "USD"))
        self.assertEqual((row["figi"], row["composite_figi"], row["share_class_figi"]),
                         ("BBG000BMX4N8", "BBG000BMX289", "BBG001S5SMQ8"))
        self.assertEqual(row["job_index"], 0)
        self.assertNotIn("_synthetic", row)
        self.assertTrue({"mic", "currency", "valid_from", "valid_to", "document_date", "instrument_id",
                         "cik", "verified", "attestation_id"}.isdisjoint(row))
        self.assertFalse(out["registry_admission"])
        self.assertFalse(out["write_enabled"])

    def test_synthetic_marker_and_temporal_gate_unchanged(self):
        self.assertTrue(run()["rows"][0]["_synthetic"])
        row = run(mode="caller-receipt")["rows"][0]
        receipt = META["received_at"]
        q = {"t":"KO", "kind":"current", "received_at":receipt, "bar_date":"2026-12-29",
             "source_at":"2026-12-29", "source_at_kind":"bar_date",
             "source_identity":{"kind":"yahoo_chart_listing","symbol":"KO","currency":"USD",
                 "exchangeTimezoneName":"America/New_York","instrumentType":"EQUITY",
                 "exchangeName":"NYQ","fullExchangeName":"NYSE"},
             "identity":{"ticker":"KO","currency":"USD","mic":"XNYS",
                 "src":"Yahoo Finance (batch, delayed)","url":"https://finance.yahoo.com/quote/KO",
                 "as_of":"2026-12-29","verified":True},
             "mic":"XNYS","exchange":"NYSE","currency":"USD",
             "src":"Yahoo Finance (batch, delayed)","url":"https://finance.yahoo.com/quote/KO"}
        sec = raw({"fields":["cik","name","ticker","exchange"],
                   "data":[[21344,"Coca-Cola","KO","NYSE"]]})
        proof = {"sec_raw":sec,"sec_url":SEC_URL,"sec_received_at":receipt,"quotes":{"KO":q},
                 "association_cutoff":receipt,"attestations":[row]}
        denied = assembly.assemble([proof], NOW, "operator-attested")
        self.assertEqual(denied["state"], "blocked")
        self.assertEqual(denied["code"], "attestation-shape")
        self.assertEqual(denied["registry"], [])
        self.assertFalse(denied["write_enabled"])

    def test_exact_source_status_and_digests(self):
        for change, code in [
            ({"source_url": f.URL+"?token=1"}, "source-or-status"),
            ({"http_status": 429}, "source-or-status"),
            ({"http_status": True}, "source-or-status"),
            ({"request_sha256":"0"*64}, "digest-mismatch"),
            ({"response_sha256":"0"*64}, "digest-mismatch"),
            ({"unknown":True}, "metadata-shape")]:
            with self.subTest(change=change): self.blocked(run(**change), code)

    def test_receipt_bounds(self):
        self.blocked(run(now="2026-12-29T05:13:27Z"), "receipt-invalid")
        self.blocked(run(now="2026-12-30T05:13:27Z"), "receipt-invalid")
        self.blocked(run(request_at="2026-12-29T05:14:00Z"), "receipt-invalid")
        self.blocked(run(received_at="2026-12-29T05:13:27"), "receipt-invalid")

    def test_strict_request_shape_and_mic_filters(self):
        for key, value in [("micCode","US"),("currency","EUR"),("marketSecDes","Govt"),
                           ("idType","ID_BB_GLOBAL"),("securityType2","ETF"),
                           ("idValue","ko"),("idValue"," KO")]:
            j = json.loads(REQ); j[0][key] = value
            with self.subTest(key=key): self.blocked(run(r=raw(j)), "job-filter")
        j = json.loads(REQ); del j[0]["micCode"]; self.blocked(run(r=raw(j)), "job-shape")
        j = json.loads(REQ); j[0]["exchCode"]="US"; self.blocked(run(r=raw(j)), "job-shape")
        j = json.loads(REQ); j[1] = {**j[0],"micCode":"XNAS"}
        self.blocked(run(r=raw(j)), "duplicate-ticker-job")
        self.blocked(run(r=raw([j[0]]*11)), "job-count")

    def test_count_and_duplicate_json_fail_closed(self):
        self.blocked(run(b=raw(json.loads(RESP)[:1])), "result-count")
        self.blocked(run(r=REQ.replace(b'"idValue":"KO"', b'"idValue":"KR","idValue":"KO"')))
        self.blocked(run(b=RESP.replace(b'"ticker":"KO"', b'"ticker":"OTHER","ticker":"KO"')))
        self.blocked(run(b=b"x"*(f.MAX_RESPONSE+1)), "body-size")

    def test_swap_ambiguous_and_multiple_results_never_choose(self):
        b = json.loads(RESP); b.reverse()
        out = run(b=raw(b))
        self.assertEqual(out["rows"], [])
        self.assertEqual(out["skipped"], {"no-result":1,"candidate-filter-conflict":1})
        b = json.loads(RESP); b[0]["data"].append(copy.deepcopy(b[0]["data"][0]))
        out = run(b=raw(b)); self.assertEqual(out["rows"], [])
        self.assertEqual(out["skipped"]["ambiguous-or-empty"], 1)

    def test_check_digit_level_and_type_validation(self):
        self.assertTrue(f.valid_figi("BBG000BMX4N8"))
        self.assertFalse(f.valid_figi("BBG000BMX4N9"))
        self.assertFalse(f.valid_figi("ABG000BMX4N8"))
        for key, invalid, reason in [("figi","BBG000BMX4N9","figi-invalid"),
          ("shareClassFIGI",None,"figi-invalid"),("figi","BBG000BMX289","figi-levels-not-distinct"),
          ("securityType2","ETF","candidate-filter-conflict")]:
            b = json.loads(RESP); b[0]["data"][0][key] = invalid
            out = run(b=raw(b))
            self.assertEqual(out["rows"], [])
            self.assertEqual(out["skipped"][reason], 1)

    def test_cross_ticker_duplicate_venue_result_blocked(self):
        b = json.loads(RESP)
        row = {**b[0]["data"][0], "ticker":"AAPL", "securityDescription":"AAPL"}
        b[1] = {"data":[row]}
        self.blocked(run(b=raw(b)), "duplicate-venue-figi")


if __name__ == "__main__":
    unittest.main()
