import contextlib
from datetime import datetime, timezone
import importlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collectors"))
# Test only the collector logic using fabricated rows, never request network.
with patch.dict(sys.modules, {"yfinance": types.ModuleType("yfinance"), "requests": types.ModuleType("requests")}):
    q = importlib.import_module("quotes_feed")

DAY="2026-12-22"
START=datetime(2026,12,22,15,0,tzinfo=timezone.utc)
RECEIPT="2026-12-22T15:03:00Z"
FINISH="2026-12-22T15:05:00Z"

class ProducerTest(unittest.TestCase):
    def run_fixture(self,count=3002,bar=DAY,now=START,history=None,past_last=0,listed_only=False,receipt=RECEIPT,finish=FINISH,mixed=False,scan_proof=False):
        rows=[[f"X{i}",None if listed_only or (mixed and i<2) else 10,1,1,100,None,"","","nasdaq"] for i in range(3002)]
        origins = {row[0]: ("directory" if listed_only or (mixed and i == 0) else "screener", tuple(row)) for i,row in enumerate(rows)}
        result={f"X{i}":{"price":10,"chg":1,"chg_pct":10,"volume":100,"prev_close":9,"date":bar if i<count-past_last else "2026-12-21","received_at":receipt} for i in range(count)}
        with tempfile.TemporaryDirectory() as d:
            old=os.getcwd()
            os.chdir(d)
            try:
                with patch.object(q,"NOW",now), patch.object(q,"utcnow",return_value=finish),patch.object(q,"errors",[]),patch.object(q,"missing",[]),patch.object(q.market_scan,"scan",return_value=rows),patch.object(q.market_scan,"coverage",{"market_denominator":None,"complete_market_verified":False,"unique_admitted":len(rows),"unique_admitted_by_source_exchange":{"directory:nasdaq" if listed_only else "screener:nasdaq":{"unique_admitted":len(rows)}}}),patch.object(q.market_scan,"notes",[]),patch.object(q.market_scan,"source","Nasdaq Trader symbol directory" if (listed_only or mixed) else "Nasdaq"),patch.object(q.market_scan,"_row_origins",origins),patch.object(q,"yahoo_batch",return_value=result) as batch,patch.object(q,"batch_changes",return_value={}),patch.object(q,"usdils",return_value={}),patch.object(q,"load_hist",return_value=history),patch.object(q.time,"sleep",return_value=None),contextlib.redirect_stdout(io.StringIO()):
                    try:q.main(observed_scan_proof=scan_proof)
                    except SystemExit:pass
                    self.requested_symbols = {sym for call in batch.call_args_list for sym in call.args[0]}
                return {x.name:json.loads(x.read_text()) for x in Path("feed").glob("*.json")}
            finally:os.chdir(old)
    def test_real_bar_date_and_receipt_separate(self):
        r=self.run_fixture()
        x=r["latest.json"]
        self.assertEqual(x["generated_at"],FINISH)
        self.assertEqual(x["started_at"],START.isoformat().replace("+00:00","Z"))
        self.assertEqual(x["quotes"]["X0"]["received_at"],RECEIPT)
        self.assertEqual(x["quotes"]["X0"]["source_at"],DAY)
        self.assertEqual(x["quotes"]["X0"]["source_at_kind"],"bar_date")
        self.assertIn("not real-time",x["delay_note"])
        self.assertTrue(r["status.json"]["collect_ok"])
        self.assertEqual(r["status.json"]["generated_at"],x["generated_at"])
    def test_old_daily_bars_regular_rejected(self):
        r=self.run_fixture(bar="2026-12-21")
        self.assertNotIn("latest.json",r)
        self.assertFalse(r["status.json"]["collect_ok"])
        self.assertEqual(r["status.json"]["status"],"collect-failed")
    def test_future_daily_bar_rejected(self):
        r=self.run_fixture(bar="2026-12-23")
        self.assertNotIn("latest.json",r)
        self.assertFalse(r["status.json"]["collect_ok"])
    def test_insufficient_current_session_coverage_rejected(self):
        r=self.run_fixture(count=3000,past_last=3)
        self.assertNotIn("latest.json",r)
        self.assertIn("collect-failed",r["status.json"]["status"])
    def test_unreadable_history_never_replaced_even_post(self):
        r=self.run_fixture(now=datetime(2026,12,22,21,25,tzinfo=timezone.utc),history=None)
        self.assertNotIn("market_hist.json",r)
    def test_history_guard_retains_archival_data(self):
        h={"dates":["2026-12-21"],"v":{"X3001":[111]},"c":{"X3001":[11]}}
        original=json.loads(json.dumps(h))
        r=self.run_fixture(now=datetime(2026,12,22,21,25,tzinfo=timezone.utc),history=h,past_last=1)
        self.assertNotIn("market_hist.json",r)
        self.assertEqual(h,original)
        self.assertEqual(r["latest.json"]["hist_days"],1)
        self.assertTrue(r["latest.json"]["legacy_hist_unverified"])
        self.assertIsNone(r["latest.json"]["verified_hist_days"])
        self.assertEqual(r["latest.json"]["history_update"],"paused_legacy_unverified")
        # Rolling back a future verified writer to this guard preserves both namespaces.
        h["verified"]={"dates":[DAY],"v":{"X0":[100]},"c":{"X0":[10]}}
        original=json.loads(json.dumps(h))
        r=self.run_fixture(now=datetime(2026,12,22,21,25,tzinfo=timezone.utc),history=h)
        self.assertNotIn("market_hist.json",r)
        self.assertEqual(h,original)

    def test_early_close_and_holiday_legacy_history_always_frozen(self):
        h={"dates":["2026-12-21"],"v":{},"c":{}}
        original=json.loads(json.dumps(h))
        for hour,minute in [(17,59),(18,5),(18,19),(18,20)]:
            start=datetime(2026,12,24,hour,minute,tzinfo=timezone.utc)
            r=self.run_fixture(bar="2026-12-24",now=start,history=h,
                               receipt=start.isoformat(),finish=start.isoformat())
            self.assertEqual(r["latest.json"]["session"],"regular" if hour<18 else "post")
            self.assertNotIn("market_hist.json",r)
            self.assertEqual(r["latest.json"]["history_update"],"paused_legacy_unverified")
            self.assertEqual(h,original)
        start=datetime(2026,12,25,15,tzinfo=timezone.utc)
        invalid=self.run_fixture(bar="2026-12-25",now=start,history=h,
                                 receipt=start.isoformat(),finish=start.isoformat())
        self.assertNotIn("latest.json",invalid)
        self.assertNotIn("market_hist.json",invalid)
        self.assertEqual(invalid["status.json"]["status"],"collect-failed")
        old=self.run_fixture(bar="2026-12-24",now=start,history=h,
                             receipt=start.isoformat(),finish=start.isoformat())
        self.assertEqual(old["latest.json"]["session"],"closed")
        self.assertNotIn("market_hist.json",old)
        self.assertEqual(h,original)

    def test_silent_unpriced_eligible_symbols_reported(self):
        r=self.run_fixture(count=3000,listed_only=True)
        x=r["latest.json"]
        self.assertEqual(x["n_quotes"],3000)
        self.assertEqual(x["missing"],["X3000","X3001"])
        self.assertEqual(x["diagnostics"]["eligible"],3002)
        self.assertEqual(x["status"],"degraded")
        self.assertTrue(r["status.json"]["collect_ok"])

    def test_mixed_fallback_only_exact_directory_missing_price_is_eligible(self):
        # Yahoo mock deliberately returns X1 too, though it should not have been requested.
        r=self.run_fixture(mixed=True)
        x=r["latest.json"]
        self.assertIn("X0",self.requested_symbols)
        self.assertNotIn("X1",self.requested_symbols)
        self.assertIn("X0",x["quotes"])
        self.assertNotIn("X1",x["quotes"])
        self.assertNotIn("X1",x["missing"])
        self.assertEqual(x["diagnostics"]["eligible"],3001)
        self.assertEqual(x["n_quotes"],3001)


    def test_raw_rvol_suppressed_even_long_legacy(self):
        h={"dates":[f"2026-12-{i:02d}" for i in range(1,11)],"v":{"X0":[100]*10},"c":{"X0":[10]*10}}
        r=self.run_fixture(history=h)
        self.assertNotIn("rvol",r["latest.json"]["quotes"]["X0"])
        self.assertNotIn("rvol_days",r["latest.json"]["quotes"]["X0"])
        self.assertNotIn("market_hist.json",r)

if __name__ == "__main__":unittest.main()
