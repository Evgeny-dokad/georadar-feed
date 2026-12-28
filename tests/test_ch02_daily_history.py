"""Offline CH-02 contract checks; no network or production writes."""
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace

import pandas as pd
from collectors import ch02_daily_history as c

NOW = datetime(2026, 12, 28, 19, 0, tzinfo=timezone.utc)
START = date(2026, 12, 21)
TODAY = date(2026, 12, 28)
META = dict(symbol="KO", currency="USD", exchangeTimezoneName="America/New_York",
            instrumentType="EQUITY", exchangeName="NYQ", fullExchangeName="NYSE")

def frame():
    dates = pd.DatetimeIndex(["2026-12-21", "2026-12-22", "2026-12-23",
                              "2026-12-24", "2026-12-28"], tz="America/New_York")
    return pd.DataFrame({"Open":[10]*5,"High":[12]*5,"Low":[9]*5,"Close":[11]*5,
                         "Volume":[100]*5,"Stock Splits":[0]*5,
                         "Adj Close":[1]*5}, index=dates)

class TestCH02(unittest.TestCase):
    def build(self, f=None, m=None, **kwargs):
        return c.build(kwargs.get("symbol","KO"),kwargs.get("start",START),
                       kwargs.get("day",TODAY),kwargs.get("receipt",NOW),
                       frame() if f is None else f, META if m is None else m)

    def test_exact_schema_closed_early_and_holiday(self):
        d=self.build()
        self.assertEqual((d["schema"],d["interval"],d["complete"],d["mic"],d["currency"]),
                         (1,"1d",True,"XNYS","USD"))
        self.assertEqual([r["time"] for r in d["rows"]],
                         ["2026-12-21","2026-12-22","2026-12-23","2026-12-24"])
        self.assertEqual(d["rows"][-1]["close"],11) # never dividend-adjusted Adj Close
        self.assertEqual(d["rows"][-1]["volume"],100)
        self.assertFalse(d["live"])
        self.assertEqual(d["updated_at"],NOW.isoformat())

    def test_unsorted_rows_sorted(self):
        self.assertEqual(self.build(frame().iloc[::-1])["rows"],self.build()["rows"])

    def test_symbol_and_listing(self):
        for delta in ({"symbol":"OTHER"},{"currency":"ILS"},{"exchangeName":"NMS"},
                      {"instrumentType":"ETF"},{"exchangeTimezoneName":"UTC"}):
            with self.subTest(delta=delta),self.assertRaises(ValueError):
                self.build(m={**META,**delta})
        with self.assertRaises(ValueError): self.build(m={})
        with self.assertRaises(ValueError): self.build(symbol="../KO")

    def test_missing_and_duplicate(self):
        f=frame()
        for broken in (f.drop(f.index[1]),pd.concat([f.iloc[:3],f.iloc[1:2],f.iloc[3:]]),
                       f.drop(columns="Stock Splits"),f.iloc[:-1]):
            with self.assertRaises(ValueError): self.build(broken)

    def test_closed_or_future_session(self):
        for day in ("2026-12-25","2026-12-27","2026-12-29"):
            f=frame(); f.index=f.index[:-1].append(pd.DatetimeIndex([day],tz="America/New_York"))
            with self.assertRaises(ValueError): self.build(f)

    def test_split_and_invalid_numeric(self):
        for col,val in (("Stock Splits",2),("Volume",-1),("High",1),("Close",float("nan"))):
            f=frame(); f.loc[f.index[0],col]=val
            with self.assertRaises(ValueError): self.build(f)
        f=frame(); f.loc[f.index[-1],"Stock Splits"]=2
        with self.assertRaises(ValueError): self.build(f)

    def test_clock_timezone_and_calendar(self):
        with self.assertRaises(ValueError): self.build(receipt=NOW.replace(tzinfo=None))
        with self.assertRaises(ValueError): self.build(receipt=datetime(2026,12,29,tzinfo=timezone.utc)+pd.Timedelta(hours=8))
        with self.assertRaises(ValueError): self.build(start=date(2025,12,31))
        f=frame();f.index=f.index.tz_localize(None)
        with self.assertRaises(ValueError): self.build(f)

    def test_collect_same_request_and_params(self):
        calls=[]
        class T:
            _price_history=SimpleNamespace(_history_metadata=META)
            def history(self,**kw): calls.append(kw);return frame()
        yf=SimpleNamespace(__version__="1.8.0",Ticker=lambda symbol:T())
        self.assertEqual(c.collect("KO",START,clock=lambda:NOW,yf_module=yf),self.build())
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0]["end"],"2026-12-29")
        self.assertEqual(calls[0]["interval"],"1d")
        self.assertFalse(calls[0]["auto_adjust"])
        self.assertFalse(calls[0]["prepost"])
        self.assertTrue(calls[0]["actions"])
        with self.assertRaises(ValueError):
            c.collect("KO",START,clock=lambda:NOW,yf_module=SimpleNamespace(__version__="other"))

if __name__ == "__main__":
    unittest.main()
