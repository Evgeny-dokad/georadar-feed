"""CC-05 exact daily ETF batch contract, offline provider doubles."""
import math
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from test_quote_producer import q

DAYS=["2026-12-18","2026-12-21","2026-12-22","2026-12-23","2026-12-24","2026-12-28"]
RECEIPT="2026-12-28T19:05:00Z"
VALUES=[100,105,110,115,120,125]

class Series:
    def __init__(self, prices, days):
        self.iloc=list(prices)
        self.index=[datetime.fromisoformat(d) if isinstance(d,str) else d for d in days]
    def __len__(self): return len(self.iloc)
    def dropna(self):
        pairs=[(v,d) for v,d in zip(self.iloc,self.index)
               if v is not None and not (isinstance(v,float) and math.isnan(v))]
        return Series([x[0] for x in pairs],[x[1] for x in pairs])

class ETFContract(unittest.TestCase):
    def run_case(self, overrides=None, symbols=None, receipt=RECEIPT, failure=False):
        symbols=q.ETFS if symbols is None else symbols
        rows={s:{"Close":Series(VALUES,DAYS)} for s in symbols}
        if overrides: rows.update({s:{"Close":series} for s,series in overrides.items()})
        with patch.object(q.yf,"download",side_effect=RuntimeError("test") if failure else None,
                          return_value=rows,create=True) as fetch,patch.object(q,"utcnow",return_value=receipt),patch.object(q,"errors",[]) as errors,patch.object(q,"missing",[]) as missing:
            out=q.batch_changes(symbols)
            fetch.assert_called_once()
            return out,list(errors),list(missing)

    def test_existing_23_etfs_one_batch_known_holiday_and_early_close(self):
        expected=["QTUM","UFO","ITA","SOXX","IGV","CIBR","BOTZ","URA","REMX","XLK","XLE","XLF","XLI",
                  "XLV","XLY","XLU","XLRE","XBI","IWM","EIS","EWT","FXI","GDX"]
        self.assertEqual(q.ETFS,expected)
        out,errors,missing=self.run_case()
        self.assertEqual(set(out),set(expected))
        self.assertFalse(errors);self.assertFalse(missing)
        for s,row in out.items():
            self.assertEqual((row["chg"],row["chg5"]),(4.167,25))
            self.assertEqual(row["source_at"],"2026-12-28")
            self.assertEqual(row["bar_date"],row["date"])
            self.assertEqual(row["source_at_kind"],"bar_date")
            self.assertEqual(row["received_at"],RECEIPT)
            self.assertEqual(row["bar_state"],"current_day_daily_aggregate")
            self.assertIn("aggregate",row["return_basis"])
            self.assertIn("delayed",row["src"])
            self.assertEqual(row["url"],"https://finance.yahoo.com/quote/"+s)
            self.assertNotIn("session",row);self.assertNotIn("kind",row)
            self.assertNotIn("ts",row);self.assertNotIn("live",row)

    def test_gap_last_session_no_returns(self):
        out,errors,missing=self.run_case({"XLK":Series(VALUES,["2026-12-17","2026-12-18","2026-12-21","2026-12-22","2026-12-23","2026-12-28"])},["XLK"])
        self.assertIsNone(out["XLK"]["chg"])
        self.assertNotIn("chg5",out["XLK"])
        self.assertTrue(errors);self.assertFalse(missing)

    def test_gap_intermediate_only_five_day_and_null_bar(self):
        out,errors,_=self.run_case({"XLK":Series([100,105,None,115,120,125],DAYS)},["XLK"])
        self.assertEqual(out["XLK"]["chg"],4.167)
        self.assertNotIn("chg5",out["XLK"])
        self.assertTrue(errors)
        out,errors,_=self.run_case({"XLK":Series(VALUES,["2026-12-17","2026-12-18","2026-12-22","2026-12-23","2026-12-24","2026-12-28"])},["XLK"])
        self.assertEqual(out["XLK"]["chg"],4.167)
        self.assertNotIn("chg5",out["XLK"])

    def test_nonfinite_and_malformed_numeric(self):
        for bad in (0,-1,float("inf"),True,"125","bad"):
            with self.subTest(bad=bad):
                out,_,missing=self.run_case({"XLK":Series(VALUES[:-1]+[bad],DAYS)},["XLK"])
                self.assertNotIn("XLK",out);self.assertIn("XLK",missing)
        for bad in (0,float("inf"),"105",True):
            with self.subTest(bad=bad):
                out,errors,_=self.run_case({"XLK":Series([100,bad,110,115,120,125],DAYS)},["XLK"])
                self.assertEqual(out["XLK"]["chg"],4.167)
                self.assertNotIn("chg5",out["XLK"])
                self.assertTrue(errors)

    def test_closed_future_duplicate_unordered_and_uncovered(self):
        for tail in ("2026-12-25","2026-12-27","2026-12-29","2026-12-24","2026-12-23","2026-12-28T10:00:00","2026-12-28T00:00:00+00:00"):
            with self.subTest(tail=tail):
                out,_,missing=self.run_case({"XLK":Series(VALUES,DAYS[:-1]+[tail])},["XLK"])
                self.assertNotIn("XLK",out);self.assertIn("XLK",missing)
        out,_,missing=self.run_case({"XLK":Series([10,11],["2025-12-30","2025-12-31"])},["XLK"])
        self.assertNotIn("XLK",out);self.assertIn("XLK",missing)

    def test_today_before_open_and_after_close_no_final_claim(self):
        out,_,missing=self.run_case(symbols=["XLK"],receipt="2026-12-28T13:00:00Z")
        self.assertNotIn("XLK",out);self.assertIn("XLK",missing)
        out,_,_=self.run_case(symbols=["XLK"],receipt="2026-12-28T23:05:00Z")
        self.assertEqual(out["XLK"]["bar_state"],"current_day_daily_aggregate")
        out,_,_=self.run_case(symbols=["XLK"],receipt="2026-12-29T13:00:00Z")
        self.assertEqual(out["XLK"]["bar_state"],"prior_session_daily_bar")
        self.assertEqual(out["XLK"]["source_at"],"2026-12-28")

    def test_single_row_and_entire_batch_failure_visible(self):
        out,errors,missing=self.run_case({"XLK":Series([125],["2026-12-28"])},["XLK"])
        self.assertIsNone(out["XLK"]["chg"])
        self.assertNotIn("chg5",out["XLK"])
        self.assertTrue(errors);self.assertFalse(missing)
        out,errors,missing=self.run_case(failure=True)
        self.assertEqual(out,{})
        self.assertTrue(errors);self.assertEqual(missing,q.ETFS)

    def test_index_paths_remain_distinct(self):
        gaps=Series(VALUES,["2026-12-17","2026-12-18","2026-12-21","2026-12-22","2026-12-23","2026-12-28"])
        out,_,_=self.run_case({"^DJI":gaps,"^IXIC":gaps},["^DJI","^IXIC","^RUT","^VIX"])
        self.assertIsNone(out["^DJI"]["chg"]);self.assertNotIn("chg5",out["^DJI"])
        self.assertIsNone(out["^IXIC"]["chg"]);self.assertNotIn("chg5",out["^IXIC"])
        self.assertEqual(out["^RUT"]["chg5"],25)
        self.assertEqual(out["^RUT"]["bar_state"],"current_day_daily_aggregate")
        self.assertEqual(out["^VIX"]["bar_state"],"provider_daily_bar_unverified_session")
        self.assertIsNone(out["^VIX"]["chg"]);self.assertNotIn("chg5",out["^VIX"])
if __name__=="__main__": unittest.main()
