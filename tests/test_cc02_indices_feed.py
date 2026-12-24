"""Exercise the real collector entrypoint and actual batch_changes with mocks."""
import contextlib
from datetime import date, datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_quote_producer import q, START, DAY, FINISH, RECEIPT

class Series:
    def __init__(self, prices, days):
        self.prices = prices
        self.index = [datetime.fromisoformat(d) for d in days]
        self.iloc = prices
    def dropna(self): return self
    def __len__(self): return len(self.prices)

def provider(symbols, **kwargs):
    # Synthetic distinguishable values, no actual market observations.
    return {s: {"Close": Series([100,105,110,115,120,125],
              ["2026-12-15","2026-12-16","2026-12-17","2026-12-18","2026-12-21",DAY])} for s in symbols}

class IndexWireTest(unittest.TestCase):
    def main(self, download, now=START):
        rows=[[f"DEMO{i}",10,1,1,100,None,"","","TEST"] for i in range(3002)]
        bars={r[0]:{"price":10,"chg":1,"chg_pct":10,"volume":100,"prev_close":9,
              "date":DAY,"received_at":RECEIPT} for r in rows}
        with tempfile.TemporaryDirectory() as d:
            old=os.getcwd(); os.chdir(d)
            try:
                with patch.object(q,"NOW",now),patch.object(q,"utcnow",return_value=FINISH),patch.object(q,"errors",[]),patch.object(q,"missing",[]),patch.object(q.market_scan,"scan",return_value=rows),patch.object(q.market_scan,"notes",[]),patch.object(q.market_scan,"source","Nasdaq"),patch.object(q,"yahoo_batch",return_value=bars),patch.object(q.yf,"download",side_effect=download,create=True) as fetch,patch.object(q,"usdils",return_value={}),patch.object(q,"load_hist",return_value=None),contextlib.redirect_stdout(io.StringIO()):
                    q.main()
                    calls=fetch.call_args_list
                return json.loads(Path("feed/latest.json").read_text()),json.loads(Path("feed/status.json").read_text()),calls
            finally: os.chdir(old)

    def test_exact_indices_in_same_batch_with_daily_source_passport(self):
        out,stat,calls=self.main(provider)
        self.assertEqual(len(calls),2)  # one existing index request, one existing ETF request
        self.assertIn("^DJI",calls[0].args[0]); self.assertIn("^RUT",calls[0].args[0])
        self.assertNotIn("DIA",calls[0].args[0]); self.assertNotIn("IWM",calls[0].args[0])
        self.assertIn("IWM",calls[1].args[0])
        self.assertEqual(calls[0].kwargs["interval"],"1d")
        for name,symbol in [("Dow Jones Industrial Average","^DJI"),("Russell 2000","^RUT")]:
            x=out["indices"][name]
            self.assertEqual(x["symbol"],symbol); self.assertEqual(x["v"],125)
            self.assertEqual(x["chg"],4.167); self.assertEqual(x["chg5"],25)
            self.assertEqual(x["source_at"],DAY);self.assertEqual(x["bar_date"],DAY)
            self.assertEqual(x["date"],DAY);self.assertEqual(x["source_at_kind"],"bar_date")
            self.assertEqual(x["received_at"],FINISH);self.assertIn("daily bars, delayed",x["src"])
            self.assertEqual(x["url"],f"https://finance.yahoo.com/quote/{symbol}")
            self.assertNotIn("session",x); self.assertNotIn("kind",x);self.assertNotIn("ts",x)
            self.assertNotIn(symbol,out["quotes"])
        self.assertTrue(stat["collect_ok"]); self.assertIn("SOX",out["indices"])

    def test_missing_and_future_not_substituted_by_etf_or_receipt(self):
        def bad(symbols,**kwargs):
            result=provider(symbols,**kwargs)
            result.pop("^DJI",None)
            if "^RUT" in result:
                result["^RUT"]["Close"]=Series([100,110],["2026-12-21","2026-12-23"])
            return result
        out,stat,calls=self.main(bad)
        self.assertNotIn("Dow Jones Industrial Average",out["indices"])
        self.assertNotIn("Russell 2000",out["indices"])
        self.assertIn("^DJI",out["missing"]);self.assertIn("^RUT",out["missing"])
        self.assertIn("IWM",out["etfs"]); self.assertEqual(stat["status"],"degraded")

    def test_entire_index_batch_failure_marks_missing(self):
        def bad(symbols,**kwargs):
            if "^DJI" in symbols:
                raise RuntimeError("synthetic provider failure")
            return provider(symbols,**kwargs)
        out,stat,calls=self.main(bad)
        self.assertEqual(len(calls),2)
        self.assertNotIn("Dow Jones Industrial Average",out["indices"])
        self.assertNotIn("Russell 2000",out["indices"])
        self.assertIn("^DJI",out["missing"]);self.assertIn("^RUT",out["missing"])
        self.assertIn("IWM",out["etfs"]);self.assertEqual(stat["status"],"degraded")

    def test_gap_suppresses_change_but_weekend_is_continuous(self):
        def gap(symbols,**kwargs):
            result=provider(symbols,**kwargs)
            if "^DJI" in result:
                # Missing actual session 21 Dec: 18 Dec cannot be called the 1d prior.
                result["^DJI"]["Close"]=Series([100,110,120,125,130,140],
                    ["2026-12-14","2026-12-15","2026-12-16","2026-12-17","2026-12-18",DAY])
                # Last pair spans weekend only, but missing intermediate
                # 17 Dec cannot be called a five-session return.
                result["^RUT"]["Close"]=Series([100,110,120,125,130,140],
                    ["2026-12-11","2026-12-14","2026-12-15","2026-12-16","2026-12-18","2026-12-21"])
            return result
        out,stat,_=self.main(gap)
        dow=out["indices"]["Dow Jones Industrial Average"]
        rut=out["indices"]["Russell 2000"]
        self.assertEqual(dow["v"],140);self.assertIsNone(dow["chg"]);self.assertNotIn("chg5",dow)
        self.assertEqual(rut["v"],140);self.assertEqual(rut["chg"],7.692);self.assertNotIn("chg5",rut)
        self.assertEqual(stat["status"],"degraded")
        # Existing paths not changed.
        self.assertEqual(out["indices"]["Nasdaq"]["chg5"],25)
        self.assertEqual(out["etfs"]["IWM"]["chg5"],25)

    def test_early_close_holiday_weekend_and_single_observation(self):
        # Veterans' ordinary days aren't holidays; Thanksgiving and its Friday
        # early close are known. Weekend and Thanksgiving skip valid sessions.
        days=["2026-11-20","2026-11-23","2026-11-24","2026-11-25","2026-11-27","2026-11-30"]
        series=Series([100,105,110,115,120,125],days)
        self.assertEqual(q.index_session_return(series,1),4.167)
        self.assertEqual(q.index_session_return(series,5),25)
        self.assertIsNone(q.index_session_return(Series([125],["2026-11-30"]),1))
        def one(symbols,**kwargs):
            result=provider(symbols,**kwargs)
            if "^DJI" in result:
                result["^DJI"]["Close"]=Series([125],[DAY])
            return result
        out,stat,_=self.main(one)
        self.assertEqual(out["indices"]["Dow Jones Industrial Average"]["v"],125)
        self.assertIsNone(out["indices"]["Dow Jones Industrial Average"]["chg"])
        self.assertNotIn("chg5",out["indices"]["Dow Jones Industrial Average"])

    def test_invalid_nonfinite_bars_not_admitted(self):
        def bad(symbols,**kwargs):
            result=provider(symbols,**kwargs)
            if "^DJI" in result:
                result["^DJI"]["Close"]=Series([100,float("inf")],["2026-12-21",DAY])
            return result
        out,stat,_=self.main(bad)
        self.assertNotIn("Dow Jones Industrial Average",out["indices"])
        self.assertIn("^DJI",out["missing"]);self.assertEqual(stat["status"],"degraded")
if __name__=="__main__": unittest.main()
