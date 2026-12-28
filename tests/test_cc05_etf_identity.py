"""Synthetic public ETF metadata only. No network or production files."""
import copy
import hashlib
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collectors"))
from cc05_etf_identity import preview_identity_proofs

NOW = datetime(2026, 12, 28, 22, tzinfo=timezone.utc)
DAY = "2026-12-28"
ROW_RECEIPT = "2026-12-28T19:59:00Z"
PROOF_RECEIPT = "2026-12-28T20:01:00Z"


def row(symbol="XLK"):
    return {"v": 10.0, "received_at": ROW_RECEIPT, "source_at": DAY,
            "source_at_kind": "bar_date", "bar_date": DAY, "date": DAY,
            "bar_state": "current_day_daily_aggregate",
            "return_basis": "delayed_current_daily_aggregate_vs_prior_daily_bar",
            "chg": 1.0, "chg5": 2.0, "src": "Yahoo Finance (daily bars, delayed)",
            "url": "https://finance.yahoo.com/quote/" + symbol}


def chart(symbol="XLK"):
    return {"chart": {"error": None, "result": [{
        "meta": {"symbol": symbol, "currency": "USD", "instrumentType": "ETF",
                 "exchangeName": "PCX", "fullExchangeName": "NYSEArca",
                 "exchangeTimezoneName": "America/New_York", "dataGranularity": "1d"},
        "timestamp": [int(datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc).timestamp())],
        "indicators": {"quote": [{"close": [10.0]}]},
    }]}}


def proof(symbol="XLK", doc=None, raw=None, **kw):
    if raw is None:
        raw = json.dumps(chart(symbol) if doc is None else doc).encode()
    return {"symbol": symbol, "source_url": "https://query1.finance.yahoo.com/v8/finance/chart/" + symbol + "?interval=1d",
            "received_at": PROOF_RECEIPT, "raw_bytes": raw,
            "raw_sha256": hashlib.sha256(raw).hexdigest(), **kw}


class CC05Identity(unittest.TestCase):
    def check(self, rows=None, evidence=None):
        return preview_identity_proofs({"XLK": row()} if rows is None else rows,
                                       [proof()] if evidence is None else evidence, now=NOW)

    def test_exact_pr271_shape_immutable(self):
        rows = {"XLK": row(), "XLF": row("XLF")}
        supplied = [proof(), proof("XLF")]
        before = copy.deepcopy((rows, supplied))
        p = self.check(rows, supplied)
        self.assertEqual((rows, supplied), before)
        self.assertFalse(p["write_authorized"])
        self.assertFalse(p["live"])
        self.assertEqual(p["rejected"], {})
        self.assertEqual(p["identities"][0], {
            "symbol": "XLK", "currency": "USD", "mic": "ARCX", "instrumentType": "ETF",
            "exchangeName": "PCX", "fullExchangeName": "NYSEArca", "exchangeTimezoneName": "America/New_York",
            "as_of": DAY, "received_at": PROOF_RECEIPT, "url": row()["url"],
            "source_url": supplied[0]["source_url"], "raw_sha256": supplied[0]["raw_sha256"],
        })
        self.assertEqual(len(p["identities"]), 2)

    def test_missing_duplicate_foreign(self):
        self.assertEqual(self.check(evidence=[])["rejected"]["XLK"], "missing-proof")
        self.assertEqual(self.check(evidence=[proof(), proof()])["rejected"]["XLK"], "duplicate-proof")
        self.assertEqual(self.check(evidence=[proof("XLF")])["code"], "unexpected-proof")

    def test_metadata_refusals(self):
        for key, value in [("currency", "ILS"), ("symbol", "XLF"), ("instrumentType", "EQUITY"),
                           ("exchangeName", "NMS"), ("fullExchangeName", "NYSE"),
                           ("exchangeTimezoneName", "UTC"), ("dataGranularity", "5m")]:
            with self.subTest(key=key):
                doc = chart()
                doc["chart"]["result"][0]["meta"][key] = value
                self.assertEqual(self.check(evidence=[proof(doc=doc)])["identities"], [])
        doc = chart()
        del doc["chart"]["result"][0]["meta"]["currency"]
        self.assertEqual(self.check(evidence=[proof(doc=doc)])["identities"], [])

    def test_raw_url_and_hash(self):
        valid = proof()
        for p in [proof(raw_sha256="0"*64), proof(source_url="http://query1.finance.yahoo.com/v8/finance/chart/XLK?interval=1d"),
                  proof(source_url="https://query1.finance.yahoo.com/v8/finance/chart/XLF?interval=1d"),
                  proof(source_url="https://evil.example/v8/finance/chart/XLK?interval=1d"),
                  proof(source_url=valid["source_url"]+"&interval=5m"), proof(source_url=valid["source_url"]+"&symbol=XLF"),
                  proof(raw=b'{"chart":{},"chart":{}}'), proof(raw=b'{"chart":NaN}'), proof(raw=b'\xff'),
                  proof(raw=b"x"*(1024*1024+1))]:
            self.assertEqual(self.check(evidence=[p])["identities"], [])

    def test_clock_and_historical_block(self):
        for ts in ["2026-12-28T19:58:00Z", "2026-12-28T22:01:00Z", "2026-12-29T00:00:00Z", "2026-12-28"]:
            self.assertEqual(self.check(evidence=[proof(received_at=ts)])["identities"], [])
        prior = {**row(), "source_at": "2026-12-24", "bar_date": "2026-12-24", "date": "2026-12-24",
                 "bar_state": "prior_session_daily_bar", "return_basis": "delayed_prior_session_daily_bars"}
        self.assertEqual(self.check({"XLK": prior})["identities"], [])
        self.assertEqual(self.check({"XLK": {**row(), "received_at": "2026-12-28T14:00:00Z"}})["identities"], [])

    def test_chart_series_refused(self):
        for edit in ["error", "duplicate-result", "future", "duplicate-day", "wrong-day", "mismatch", "missing", "boolean", "float-timestamp", "demo"]:
            with self.subTest(edit=edit):
                doc = chart()
                r = doc["chart"]["result"][0]
                ts = r["timestamp"]
                values = r["indicators"]["quote"][0]["close"]
                if edit == "error": doc["chart"]["error"] = {"code": "Bad"}
                elif edit == "duplicate-result": doc["chart"]["result"].append(r)
                elif edit == "future": ts[0] = int(NOW.timestamp())
                elif edit == "duplicate-day": ts.append(ts[0]+60); values.append(10)
                elif edit == "wrong-day": ts[0] -= 86400
                elif edit == "mismatch": values[0] = 10.01
                elif edit == "missing": values[0] = None
                elif edit == "boolean": values[0] = True
                elif edit == "float-timestamp": ts[0] = float(ts[0])
                elif edit == "demo": doc["_demo"] = True
                self.assertEqual(self.check(evidence=[proof(doc=doc)])["identities"], [])

    def test_row_contract_conflict(self):
        for patch in [{"v": 0}, {"v": True}, {"v": "10"}, {"source_at_kind": "timestamp"},
                      {"retained": False}, {"session": "regular"}, {"bar_date": "2026-12-24"},
                      {"source_at": "2026-12-24"}, {"src": "other"}, {"chg": None},
                      {"chg5": "2"}, {"_synthetic": True}]:
            self.assertEqual(self.check({"XLK": {**row(), **patch}})["identities"], [])

    def test_bounded_inputs_no_identity_output(self):
        self.assertEqual(self.check(evidence=[proof()]*24)["code"], "input-invalid")
        self.assertEqual(self.check(rows={"../bad": row()})["code"], "input-invalid")
        self.assertEqual(preview_identity_proofs({"XLK": row()}, [proof()], now=NOW.replace(tzinfo=None))["code"], "input-invalid")


if __name__ == "__main__":
    unittest.main()
