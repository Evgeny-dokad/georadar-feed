"""Synthetic same-response listing metadata contract for yfinance 1.8.0."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from test_quote_producer import q, START, DAY, RECEIPT, FINISH
from test_data16_prior_session import Bars

def meta(symbol, **edits):
    return dict(symbol=symbol, currency="USD", exchangeName="NMS", fullExchangeName="NasdaqGS",
                exchangeTimezoneName="America/New_York", instrumentType="EQUITY", **{}) | edits

class CachedListingTest(unittest.TestCase):
    def run_batch(self, symbols, metadata):
        calls = []
        lock = threading.Lock()
        class Ticker:
            def __init__(self, symbol):
                self.symbol = symbol
                self._price_history = None
            def history(self, **kwargs):
                with lock:
                    calls.append((self.symbol, kwargs))
                self._price_history = SimpleNamespace(_history_metadata=metadata.get(self.symbol))
                return Bars([100,110], ["2026-12-21", DAY])
            @property
            def history_metadata(self):
                raise AssertionError("metadata HTTP access forbidden")
            def get_history_metadata(self):
                raise AssertionError("metadata HTTP access forbidden")
            @property
            def info(self):
                raise AssertionError("info HTTP access forbidden")
        with patch.object(q.yf, "__version__", "1.8.0", create=True), \
             patch.object(q.yf, "Ticker", Ticker, create=True), \
             patch.object(q.yf, "download", side_effect=AssertionError("second chart request"), create=True), \
             patch.object(q, "_stock_chunk_session") as session, \
             patch.object(q, "utcnow", return_value=RECEIPT), \
             patch.object(q.os, "cpu_count", return_value=2):
            result = q.yahoo_batch(symbols, chunk=3)
        self.assertEqual(sorted(s for s, _ in calls), sorted(set(s.replace("/", "-").replace("^", "-P") for s in symbols)))
        self.assertEqual(session.call_count, (len(calls)+2)//3)
        for _, kwargs in calls:
            self.assertEqual(kwargs, dict(period="5d", interval="1d", start=None, end=None,
                                          prepost=False, actions=False, auto_adjust=False, back_adjust=False,
                                          repair=False, rounding=False, keepna=False, timeout=10, raise_errors=True))
        return result

    def test_success_and_all_exact_listing_mappings(self):
        pairs = [("NMS","NasdaqGS"), ("NGM","NasdaqGM"), ("NCM","NasdaqCM"),
                 ("NYQ","NYSE"), ("ASE","NYSE American"), ("PCX","NYSEArca")]
        data = {f"DEMO{i}":meta(f"DEMO{i}", exchangeName=code, fullExchangeName=name)
                for i,(code,name) in enumerate(pairs)}
        result=self.run_batch(list(data),data)
        self.assertEqual(set(result),set(data))
        for symbol,row in result.items():
            self.assertEqual(row["source_identity"],data[symbol])
            self.assertEqual(row["date"],DAY)
            self.assertEqual(row["received_at"],RECEIPT)
            self.assertEqual(row["prev_close_date"],"2026-12-21")
            self.assertEqual(row["price"],110)
    def test_missing_conflict_unknown_not_attested(self):
        data = {"DEMO0":None,
                "DEMO1":meta("DEMO1",currency="CAD"),
                "DEMO2":meta("DEMO2",fullExchangeName="NYSE"),
                "DEMO3":meta("OTHER"),
                "DEMO4":meta("DEMO4",exchangeTimezoneName="UTC"),
                "DEMO5":meta("DEMO5",instrumentType="ETF"),
                "DEMO6":meta("DEMO6",exchangeName="UNKNOWN")}
        result=self.run_batch(list(data),data)
        self.assertNotIn("DEMO3",result) # explicit wrong instrument cannot publish
        for symbol in set(data)-{"DEMO3"}:
            self.assertNotIn("source_identity",result[symbol])
            self.assertEqual(result[symbol]["price"],110)
    def test_aliases_not_attested(self):
        result=self.run_batch(["DEMO/A","DEMO-A"],{"DEMO-A":meta("DEMO-A")})
        self.assertEqual(len(result),1)
        row=next(iter(result.values()))
        self.assertNotIn("source_identity",row)
        self.assertIsNone(row["prev_close_date"])
        result=self.run_batch(["DEMO/A"],{"DEMO-A":meta("DEMO-A")})
        self.assertNotIn("source_identity",result["DEMO/A"])
    def test_unknown_library_version_falls_back_without_metadata_calls(self):
        with patch.object(q.yf,"__version__","9.9.9",create=True), \
             patch.object(q.yf,"Ticker",side_effect=AssertionError("unverified version"),create=True), \
             patch.object(q.yf,"download",return_value={"DEMO":Bars([1,2],["2026-12-21",DAY])},create=True) as download:
            row=q.yahoo_batch(["DEMO"])["DEMO"]
        self.assertEqual(download.call_count,1)
        self.assertNotIn("source_identity",row)
    def test_entrypoint_identity_only_from_chart_and_corroborated_listing(self):
        rows=[[f"DEMO{i}",10,1,1,100,None,"","","nasdaq"] for i in range(3002)]
        ys={r[0]:{"price":10,"chg":1,"chg_pct":10,"volume":100,"prev_close":9,
                  "prev_close_date":"2026-12-21","date":DAY,"received_at":RECEIPT}
            for r in rows[:-1]}
        ys["DEMO0"]["source_identity"]=meta("DEMO0")
        ys["DEMO1"]["source_identity"]=meta("DEMO1",exchangeName="NYQ",fullExchangeName="NYSE")
        ys["DEMO2"]["source_identity"]=meta("DEMO2",currency="JPY")
        ys["DEMO3"]["source_identity"]=meta("DEMO3",exchangeName="NYQ",fullExchangeName="NYSE")
        rows[3][8]="nyse"
        ys["DEMO4"]["source_identity"]=meta("DEMO4",exchangeName="ASE",fullExchangeName="NYSE American")
        rows[4][8]="amex"
        ys["DEMO5"]["source_identity"]=meta("DEMO5",exchangeName="PCX",fullExchangeName="NYSEArca")
        rows[5][8]="arca"
        with tempfile.TemporaryDirectory() as d:
            old=os.getcwd();os.chdir(d)
            try:
                with patch.object(q,"NOW",START),patch.object(q,"utcnow",return_value=FINISH),patch.object(q,"errors",[]),patch.object(q,"missing",[]),patch.object(q.market_scan,"scan",return_value=rows),patch.object(q.market_scan,"notes",[]),patch.object(q.market_scan,"source","Nasdaq"),patch.object(q,"yahoo_batch",return_value=ys),patch.object(q,"batch_changes",return_value={}),patch.object(q,"usdils",return_value={}),patch.object(q,"load_hist",return_value=None),contextlib.redirect_stdout(io.StringIO()):
                    q.main()
                out=json.loads(Path("feed/latest.json").read_text())
            finally:os.chdir(old)
        for i,mic,exchange in [(0,"XNAS","NASDAQ"),(3,"XNYS","NYSE"),(4,"XASE","AMEX"),(5,"ARCX","NYSE ARCA")]:
            row=out["quotes"][f"DEMO{i}"]
            self.assertEqual(row["currency"],"USD")
            self.assertEqual(row["mic"],mic)
            self.assertEqual(row["exchange"],exchange)
            self.assertEqual(row["identity"],dict(ticker=f"DEMO{i}",currency="USD",mic=mic,src=row["src"],url=row["url"],as_of=DAY,verified=True))
            self.assertEqual(row["source_identity"],{"kind":"yahoo_chart_listing",**ys[f"DEMO{i}"]["source_identity"]})
            self.assertEqual(row["source_at"],DAY)
            self.assertEqual(row["source_at_kind"],"bar_date")
            self.assertEqual(row["received_at"],RECEIPT)
            self.assertEqual(row["ts"],START.isoformat().replace("+00:00","Z")) # legacy, never price time
        for i in [1,2,6,3001]:
            row=out["quotes"][f"DEMO{i}"]
            for key in ["identity","source_identity","currency","mic","exchange"]:
                self.assertNotIn(key,row)
        self.assertIn("yahoo source identity: conflicting listing",out["errors"])
if __name__=="__main__":
    unittest.main()
