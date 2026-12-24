import contextlib
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from test_quote_producer import q, START, DAY, FINISH, RECEIPT

class Column:
    def __init__(self, rows): self.iloc = rows

class Bars:
    def __init__(self, prices, days):
        self.index = [datetime.fromisoformat(d) for d in days]
        self.cols = {"Close": Column(prices), "Volume": Column([100]*len(prices))}
    def __getitem__(self, name): return self if isinstance(name,list) else self.cols[name]
    def __len__(self): return len(self.index)
    def dropna(self): return self

class PriorSessionTest(unittest.TestCase):
    def batch(self, prices, days):
        with patch.object(q.yf,"download",return_value={"DEMO":Bars(prices,days)},create=True),patch.object(q,"utcnow",return_value=RECEIPT):
            return q.yahoo_batch(["DEMO"])["DEMO"]
    def test_actual_prior_session_and_holiday(self):
        for days in [["2026-12-21","2026-12-22"],["2026-12-18","2026-12-21"],["2026-11-25","2026-11-27"],["2026-11-27","2026-11-30"]]:
            with self.subTest(days=days):
                row=self.batch([100,110],days)
                self.assertEqual(row["prev_close"],100)
                self.assertEqual(row["prev_close_date"],days[0])
                self.assertEqual(row["date"],days[1]);self.assertEqual(row["chg"],10)
                self.assertEqual(row["chg_pct"],10);self.assertEqual(row["received_at"],RECEIPT)
    def test_missing_previous_and_unknown_calendar_keep_price_only(self):
        fixtures=[([100,110],["2026-12-18",DAY]),([110],[DAY]),([0,110],["2026-12-21",DAY]),
                    ([100,110],["2026-12-19","2026-12-21"]),([100,110],["2025-12-30","2025-12-31"])]
        for prices,days in fixtures:
            with self.subTest(days=days,prices=prices):
                x=self.batch(prices,days)
                self.assertEqual(x["price"],110)
                for key in ("prev_close","prev_close_date","chg","chg_pct"):self.assertIsNone(x[key])
    def test_alias_collision_cannot_authenticate_prior(self):
        with patch.object(q.yf,"download",return_value={"DEMO-A":Bars([100,110],["2026-12-21",DAY])},create=True),patch.object(q,"utcnow",return_value=RECEIPT):
            result=q.yahoo_batch(["DEMO/A","DEMO-A"])
        self.assertEqual(len(result),1)
        x=next(iter(result.values()))
        self.assertEqual(x["price"],110);self.assertIsNone(x["prev_close_date"])
        self.assertIsNone(x["prev_close"]);self.assertIsNone(x["chg_pct"])
    def test_entrypoint_preserves_verified_pair_and_no_fallback_date(self):
        rows=[[f"DEMO{i}",10,1,1,100,None,"","","TEST"] for i in range(3002)]
        ys={r[0]:{"price":10,"chg":1,"chg_pct":10,"volume":100,"prev_close":9,"prev_close_date":"2026-12-21",
              "date":DAY,"received_at":RECEIPT} for r in rows[:-1]}
        ys["DEMO0"].update(prev_close=None,prev_close_date=None,chg=None,chg_pct=None)
        with tempfile.TemporaryDirectory() as d:
            old=os.getcwd();os.chdir(d)
            try:
                with patch.object(q,"NOW",START),patch.object(q,"utcnow",return_value=FINISH),patch.object(q,"errors",[]),patch.object(q,"missing",[]),patch.object(q.market_scan,"scan",return_value=rows),patch.object(q.market_scan,"notes",[]),patch.object(q.market_scan,"source","Nasdaq"),patch.object(q,"yahoo_batch",return_value=ys),patch.object(q,"batch_changes",return_value={}),patch.object(q,"usdils",return_value={}),patch.object(q,"load_hist",return_value=None),contextlib.redirect_stdout(io.StringIO()):
                    q.main()
                out=json.loads(Path("feed/latest.json").read_text())
                self.assertEqual(out["quotes"]["DEMO1"]["prev_close_date"],"2026-12-21")
                self.assertEqual(out["quotes"]["DEMO1"]["source_at"],DAY)
                self.assertEqual(out["quotes"]["DEMO1"]["source_at_kind"],"bar_date")
                self.assertEqual(out["quotes"]["DEMO1"]["received_at"],RECEIPT)
                self.assertIsNone(out["quotes"]["DEMO0"]["prev_close_date"])
                self.assertIsNone(out["quotes"]["DEMO0"]["chg_pct"])
                self.assertNotIn("prev_close_date",out["quotes"]["DEMO3001"])
                self.assertEqual(out["quotes"]["DEMO3001"]["source_at_kind"],"unknown")
            finally:os.chdir(old)
if __name__=="__main__":unittest.main()
