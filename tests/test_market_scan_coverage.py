"""Regression for the existing Nasdaq screener/directory coverage boundary."""
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collectors"))
with patch.dict(sys.modules, {"requests": types.ModuleType("requests")}):
    m = importlib.import_module("market_scan")


def screen(symbol):
    return {"symbol": symbol, "lastsale": "$10", "marketCap": "1000", "sector": "Technology"}


def listed(symbol, exchange="nyse"):
    return [symbol, None, None, None, None, None, "", "", exchange]


class MarketScanCoverageTest(unittest.TestCase):
    def test_large_partial_screener_uses_existing_directory_and_deduplicates(self):
        source_rows = [screen(f"X{i}") for i in range(3001)]
        with patch.object(m, "fetch", side_effect=[source_rows, [], [screen("AMEX")]]) as fetch, \
             patch.object(m, "symdir", return_value=[listed("X0"), listed("NY1"), listed("NY1")]) as directory:
            rows = m.scan()
        self.assertEqual(fetch.call_count, 3)
        directory.assert_called_once_with()
        self.assertEqual(len(rows), 3003)
        self.assertEqual(len(rows), len({r[0] for r in rows}))
        self.assertEqual(rows[0][5:7], [1000, "Technology"])
        self.assertEqual(rows[-1], listed("NY1"))
        self.assertIn("nasdaq screener nyse: no unique eligible rows", m.notes)
        self.assertTrue(m.source.startswith("Nasdaq Trader"))

    def test_no_extra_requests_when_all_exchanges_admit_rows(self):
        with patch.object(m, "fetch", side_effect=[[screen(f"X{i}") for i in range(2999)], [screen("NY")], [screen("AM")]]) as fetch, \
             patch.object(m, "symdir") as directory:
            rows = m.scan()
        self.assertEqual(len(rows), 3001)
        self.assertEqual(fetch.call_count, 3)
        directory.assert_not_called()
        self.assertEqual(m.notes, [])
        self.assertEqual(m.source, m.SCREENER_SOURCE)

    def test_small_successful_screener_still_reports_partial_source(self):
        with patch.object(m, "fetch", side_effect=[[screen("X")], [screen("NY")], [screen("AM")]]), \
             patch.object(m, "symdir", return_value=[listed("NY1")]) as directory:
            self.assertEqual(len(m.scan()), 4)
        directory.assert_called_once_with()
        self.assertIn("nasdaq screener: fewer than 3000 unique eligible rows", m.notes)

    def test_failed_first_exchange_keeps_early_break_and_two_directory_bound(self):
        hdr = "Symbol|Security Name|ETF|Test Issue"
        other = "ACT Symbol|Security Name|ETF|Test Issue|Exchange"
        responses = [types.SimpleNamespace(text=hdr+"\nAAA|Alpha|N|N", raise_for_status=lambda: None),
                     types.SimpleNamespace(text=other+"\nBBB|Beta|N|N|N", raise_for_status=lambda: None)]
        with patch.object(m, "fetch", return_value=[]) as fetch, \
             patch.object(m.requests, "get", side_effect=responses, create=True) as get:
            rows = m.scan()
        fetch.assert_called_once_with("nasdaq")
        self.assertEqual(get.call_count, 2)
        self.assertEqual([r[0] for r in rows], ["AAA", "BBB"])
        self.assertTrue(all(r[1] is None and r[5] is None and not r[6] for r in rows))

    def test_empty_http_success_is_failure_after_existing_retry_bound(self):
        response = types.SimpleNamespace(json=lambda: {"data": {"rows": []}}, raise_for_status=lambda: None)
        m.notes.clear()
        with patch.object(m.requests, "get", return_value=response, create=True) as get, \
             patch.object(m.time, "sleep", return_value=None):
            self.assertEqual(m.fetch("nyse"), [])
        self.assertEqual(get.call_count, 3)
        self.assertIn("nasdaq screener nyse: ValueError", m.notes)

    def test_bad_directory_header_fails_instead_of_silently_returning_empty(self):
        with self.assertRaises(ValueError):
            m.parse_symdir("Symbol|Other\nX|Y", "nasdaq")
        with self.assertRaises(ValueError):
            m.parse_symdir("ACT Symbol|Security Name|ETF|Test Issue\nX|Y|N|N")

    def test_empty_directory_is_not_claimed_healthy(self):
        body = "Symbol|Security Name|ETF|Test Issue\nX|Alpha|Y|N"
        response = types.SimpleNamespace(text=body, raise_for_status=lambda: None)
        m.notes.clear()
        with patch.object(m.requests, "get", return_value=response, create=True) as get:
            self.assertEqual(m.symdir(), [])
        self.assertEqual(get.call_count, 2)
        self.assertTrue(any(x.startswith("symbol directory nasdaqlisted.txt:") for x in m.notes))


if __name__ == "__main__":
    unittest.main()
