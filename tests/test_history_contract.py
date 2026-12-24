"""Synthetic CH-02 producer adapter (CI has no pandas/yfinance install)."""
from datetime import datetime
from copy import deepcopy
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1] / "collectors"))
from history_contract import (build_history, merge_history, HistoryRejected, OPTIONS, VERSION, NY)


class Index(list):
    tz = NY


class Frame:
    columns = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]

    def __init__(self, days):
        self.index = Index([datetime.fromisoformat(d).replace(tzinfo=NY) for d in days])
        self.iloc = [{"Open": 100, "High": 110, "Low": 90, "Close": 105, "Adj Close": 77,
                      "Volume": 12345} for _ in days]


def meta():
    return dict(symbol="DEMO",currency="USD",exchangeName="NMS",fullExchangeName="NasdaqGS",
                exchangeTimezoneName="America/New_York",instrumentType="EQUITY")


def registry():
    return [dict(verified=True,instrument_id="external:DEMO",ticker="DEMO",exchange="XNAS",
                 valid_from="2026-01-01",valid_to=None,type="equity",source="synthetic registry fixture")]


def proof():
    return dict(verified=True,provider="Yahoo Finance",library_version=VERSION,ticker="DEMO",
                mic="XNAS",adjustment="split-adjusted",source="synthetic independent adjustment fixture",
                valid_from="2026-01-01",valid_through="2027-12-31",verified_at="2026-12-18T22:00:00Z")


def build(days, at="2026-12-24T17:59:00Z", **overrides):
    args=dict(library_version=VERSION,history_options=OPTIONS.copy(),received_at=at,
              now=at,registry=registry(),adjustment_evidence=proof())
    bars=overrides.pop("bars",Frame(days))
    metadata=overrides.pop("metadata",meta())
    args.update(overrides)
    return build_history("DEMO",bars,metadata,**args)


class HistoryContractTest(unittest.TestCase):
    days=["2026-12-18","2026-12-21","2026-12-22","2026-12-23","2026-12-24"]

    def test_exact_consumer_shape_and_no_adjclose_substitute(self):
        d=build(self.days)
        self.assertEqual((d["schema"],d["ticker"],d["interval"],d["complete"],d["currency"],d["mic"],
                          d["instrument_id"],d["adjustment"]), (1,"DEMO","1d",True,"USD","XNAS","external:DEMO","split-adjusted"))
        self.assertEqual(d["coverage_through"],"2026-12-23")
        self.assertEqual(d["updated_at"],"2026-12-24T17:59:00Z")
        self.assertEqual([r["time"] for r in d["rows"]],self.days[:-1])
        self.assertEqual(d["rows"][-1]["close"],105) # NOT Adj Close=77
        self.assertEqual(d["rows"][-1]["volume"],12345)
        self.assertEqual(d["rows"][-1]["instrument_id"],d["instrument_id"])
        self.assertEqual(d["provenance"]["kind"],"same_response_daily_chart")

    def test_same_day_is_never_claimed_final_even_after_early_close(self):
        self.assertEqual(build(self.days,at="2026-12-24T22:30:00Z")["coverage_through"],"2026-12-23")
        self.assertEqual(build(self.days,at="2026-12-25T05:00:00Z")["coverage_through"],"2026-12-24")
        # 25 holiday, then weekend; prior early-close session is accepted.
        self.assertEqual(build(self.days,at="2026-12-28T14:31:00Z")["coverage_through"],"2026-12-24")

    def test_holidays_future_and_missing_sessions_rejected(self):
        cases=[self.days[:-2]+[self.days[-1]],["2026-12-21","2026-12-22"],
               ["2026-12-23","2026-12-24","2026-12-25"],
               ["2026-12-21","2026-12-23"],["2026-12-23","2026-12-23"],["2026-12-23","2026-12-22"]]
        for rows in cases:
            with self.subTest(rows=rows),self.assertRaises(HistoryRejected):
                build(rows)
        with self.assertRaises(HistoryRejected):
            build(["2026-12-24","2026-12-25"],at="2026-12-28T14:31:00Z")
        with self.assertRaises(HistoryRejected):
            build(["2025-12-29","2025-12-30","2025-12-31"],at="2026-01-02T14:31:00Z")

    def test_missing_adjustment_proof_and_request_basis(self):
        for evidence in (None,dict(proof(),verified=False),dict(proof(),adjustment="adjusted"),
                         dict(proof(),valid_from="2026-12-22"),dict(proof(),source=""),
                         dict(proof(),verified_at="2026-12-25T04:00:00Z")):
            with self.assertRaises(HistoryRejected):
                build(self.days,adjustment_evidence=evidence)
        for changes in (dict(OPTIONS,auto_adjust=True),dict(OPTIONS,actions=0),dict(OPTIONS,prepost=True),
                        dict(OPTIONS,period="1y")):
            with self.assertRaises(HistoryRejected):
                build(self.days,history_options=changes)
        with self.assertRaises(HistoryRejected):
            build(self.days,library_version="1.8.1")
        self.assertEqual(build(self.days,adjustment_evidence=dict(proof(),adjustment="raw"))["adjustment"],"raw")

    def test_same_response_identity_and_temporal_registry(self):
        for md in (dict(meta(),symbol="OTHER"),dict(meta(),currency="CAD"),dict(meta(),exchangeName="NYQ"),
                   dict(meta(),instrumentType="ETF"),None):
            with self.assertRaises(HistoryRejected):
                build(self.days,metadata=md)
        for aliases in ([],[dict(registry()[0],verified=False)],[dict(registry()[0],valid_from="2026-12-22")],
                        [registry()[0],dict(registry()[0],instrument_id="external:OTHER")],
                        [dict(registry()[0],valid_to="2026-12-22"),
                         dict(registry()[0],valid_from="2026-12-22",instrument_id="external:OTHER")],
                        [registry()[0],dict(registry()[0],ticker="OTHER")]):
            with self.assertRaises(HistoryRejected):
                build(self.days,registry=aliases)

    def test_no_fabricated_ohlcv_bad_timezone_and_clock(self):
        for k,v in [("High",99),("Low",106),("Volume",-1),("Volume",float("nan")),("Open","100"),("Close",True)]:
            f=Frame(self.days);f.iloc[0][k]=v
            with self.assertRaises(HistoryRejected):
                build(self.days,bars=f)
        f=Frame(self.days);f.columns=["Close","Volume"]
        with self.assertRaises(HistoryRejected):build(self.days,bars=f)
        f=Frame(self.days);f.index[0]=f.index[0].replace(tzinfo=None)
        with self.assertRaises(HistoryRejected):build(self.days,bars=f)
        with self.assertRaises(HistoryRejected):build(self.days,now="2026-12-24T17:58:00Z")

    def test_incremental_repeat_gap_conflict_and_basis_change(self):
        old=build(self.days)
        repeat=build(self.days,at="2026-12-24T22:30:00Z")
        self.assertIs(merge_history(old,repeat,registry=registry(),now=repeat["updated_at"]),old)
        incoming=build(self.days,at="2026-12-25T05:00:00Z")
        merged=merge_history(old,incoming,registry=registry(),now=incoming["updated_at"])
        self.assertEqual([r["time"] for r in merged["rows"]],self.days)
        self.assertEqual(len(old["rows"]),4)
        for mod in ("conflict","adjustment","receipt"):
            d=deepcopy(incoming)
            if mod=="conflict":d["rows"][0]["volume"]+=1
            elif mod=="adjustment":d["adjustment"]="raw"
            else:d["updated_at"]="2026-12-25T04:59:59Z";d["coverage_through"]="2026-12-23"
            with self.assertRaises(HistoryRejected):merge_history(old,d,registry=registry(),now=incoming["updated_at"])
        later=build(["2026-12-29","2026-12-30"],at="2026-12-31T14:30:00Z")
        with self.assertRaises(HistoryRejected):merge_history(merged,later,registry=registry(),now=later["updated_at"])

if __name__=="__main__":
    unittest.main()
