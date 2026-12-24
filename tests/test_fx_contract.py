"""Synthetic only: optional FX identity/digest, publication and Drive validation."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from collectors import fx_contract as f
from collectors import publish_feed as p
from collectors import drive_delivery as d
from test_quote_producer import q, START, DAY, RECEIPT, FINISH
from test_publish_feed import payload, status, save

OBS="2026-12-22T12:00:00.1234567Z"
RAW={"key":"USD","currentExchangeRate":3.125,"currentChange":0.125,"lastUpdate":OBS}


class FXContractTest(unittest.TestCase):
    def release(self):
        l,s=payload(FINISH),status(FINISH)
        l["usdils"]={"boi":f.boi_record(RAW,RECEIPT)}
        l["release"]["fx_digest"]=f.fx_digest(l["usdils"])
        s["fx_digest"]=l["release"]["fx_digest"]
        return l,s
    def pairs(self,l,s,good):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);inp=root/"next";old=root/"prev";old.mkdir()
            paths={"latest.json":save(inp/"latest.json",l),"status.json":save(inp/"status.json",s)}
            if good:
                self.assertEqual(set(p.choose_update(old,paths)),set(paths))
                self.assertEqual(set(d.load_release(inp)),set(paths))
            else:
                with self.assertRaises(p.Rejected): p.choose_update(old,paths)
                with self.assertRaises(d.DeliveryError): d.load_release(inp)
    def test_old_compatible_and_new_exact(self):
        self.pairs(payload(FINISH),status(FINISH),True)
        l,s=self.release();self.pairs(l,s,True)
        self.assertNotEqual(l["release"]["fx_digest"],l["release"]["digest"])
        self.assertEqual(l["usdils"]["boi"]["source_at"],OBS)
        self.assertEqual(l["usdils"]["boi"]["received_at"],RECEIPT)
    def test_tamper_and_lone_digest(self):
        for change in ("price","status","missing","only_status"):
            with self.subTest(change=change):
                l,s=self.release()
                if change=="price": l["usdils"]["boi"]["price"]=4
                if change=="status": s["fx_digest"]="a"*64
                if change=="missing": del s["fx_digest"]
                if change=="only_status": del l["release"]["fx_digest"]
                self.pairs(l,s,False)
    def test_identity_and_clock_reject_even_rehashed(self):
        for field,v in (("currency","USD"),("base_currency","ILS"),("src","other"),("url","https://example.invalid"),("source_at","2026-12-23T00:00:00Z"),("received_at","2026-12-23T00:00:00Z"),("retained",True)):
            with self.subTest(field=field):
                l,s=self.release();l["usdils"]["boi"][field]=v
                if field=="source_at": l["usdils"]["boi"]["ts"]=v
                l["release"]["fx_digest"]=s["fx_digest"]=f.fx_digest(l["usdils"])
                self.pairs(l,s,False)
    def test_exact_submillisecond_order_and_invalid_dates(self):
        with self.assertRaises(ValueError):
            f.boi_record({**RAW,"lastUpdate":"2026-12-22T12:00:00.1234567Z"},"2026-12-22T12:00:00.1234566Z")
        for invalid in ("2026-02-30T12:00:00Z","2026-12-22","2026-12-22T12:00:00","2026-12-22T12:00:00.12345678Z"):
            with self.assertRaises(ValueError): f.boi_record({**RAW,"lastUpdate":invalid},RECEIPT)
    def test_no_official_rate_is_explicit_not_stock_failure(self):
        l,s=self.release();l["usdils"]={"market":{"price":3.2}}
        l["release"]["fx_digest"]=s["fx_digest"]=f.fx_digest(l["usdils"])
        self.pairs(l,s,True)
    def test_status_only_cannot_claim_other_fx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);l,s=self.release();save(root/"latest.json",l)
            s["fx_digest"]="a"*64
            with self.assertRaises(p.Rejected):p.choose_update(root,{"status.json":save(root/"incoming/status.json",s)})
    def test_boi_collection_uses_one_exact_USD_record(self):
        market=SimpleNamespace(info={})
        def collect(rows):
            with patch.object(q.requests,"get",return_value=SimpleNamespace(raise_for_status=lambda:None,json=lambda:{"exchangeRates":rows}),create=True),patch.object(q.yf,"Ticker",return_value=market,create=True),patch.object(q,"utcnow",return_value=RECEIPT),patch.object(q,"errors",[]),patch.object(q,"missing",[]):
                value=q.usdils()
                return value, list(q.errors),list(q.missing)
        actual,errors,_=collect([RAW,{"key":"EUR"}])
        self.assertEqual(actual["boi"],f.boi_record(RAW,RECEIPT))
        self.assertFalse(errors)
        for invalid in ([RAW,RAW],[{"key":"EUR"}],[{**RAW,"lastUpdate":"2026-12-23T00:00:00Z"}]):
            value,errors,missing=collect(invalid)
            self.assertNotIn("boi",value);self.assertTrue(errors);self.assertIn("USDILS",missing)

    def test_producer_entrypoint_binds_actual_output(self):
        rows=[[f"FAKE{i}",10,1,1,100,None,"","","TEST"] for i in range(3002)]
        ys={r[0]:{"price":10,"chg":1,"chg_pct":10,"volume":100,"prev_close":9,"date":DAY,"received_at":RECEIPT} for r in rows}
        with tempfile.TemporaryDirectory() as tmp:
            cwd=os.getcwd();os.chdir(tmp)
            try:
                with patch.object(q,"NOW",START),patch.object(q,"utcnow",return_value=FINISH),patch.object(q,"errors",[]),patch.object(q,"missing",[]),patch.object(q.market_scan,"scan",return_value=rows),patch.object(q.market_scan,"notes",[]),patch.object(q.market_scan,"source","Nasdaq"),patch.object(q,"yahoo_batch",return_value=ys),patch.object(q,"batch_changes",return_value={}),patch.object(q,"usdils",return_value={"boi":f.boi_record(RAW,RECEIPT)}),patch.object(q,"load_hist",return_value=None),contextlib.redirect_stdout(io.StringIO()):
                    q.main()
                l=json.loads(Path("feed/latest.json").read_text());s=json.loads(Path("feed/status.json").read_text())
                f.validate_fx_pair(l,s);self.assertEqual(l["usdils"]["boi"]["source_at"],OBS)
            finally:os.chdir(cwd)


if __name__=="__main__":unittest.main()
