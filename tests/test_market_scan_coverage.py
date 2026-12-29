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
             patch.object(m, "symdir", return_value=[listed("X0", "nasdaq"), listed("NY1"), listed("NY1")]) as directory:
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

    def test_unknown_flags_and_exchange_are_not_admitted(self):
        stats = {}
        hdr = "ACT Symbol|Security Name|ETF|Test Issue|Exchange"
        text = hdr + "\nGOOD|Good Corp|N|N|N\nBAD|Bad Corp||N|N\nBAD2|Bad Two|N|?|N\nBAD3|Bad Three|N|N|?\nETF|Fund|Y|N|N\nTEST|Test Corp|N|Y|N\nBAD4|Broken|N|N|N|Extra\nBROKEN\nFile Creation Time: 20261228|"
        self.assertEqual(m.parse_symdir(text, stats=stats), [listed("GOOD")])
        self.assertEqual(stats["directory:nyse"]["unknown_flag_rejected"], 2)
        self.assertEqual(stats["directory:nyse"]["excluded_type"], 2)
        self.assertEqual(stats["directory:unknown"]["unknown_exchange_rejected"], 1)
        self.assertEqual(stats["directory:nyse"]["malformed"], 1)
        self.assertEqual(stats["directory:unknown"]["malformed"], 1)
        self.assertEqual(stats["directory:nyse"]["type_unverified_admitted"], 1)

    def test_duplicate_columns_and_exact_symbol_fail_closed(self):
        with self.assertRaises(ValueError):
            m.parse_symdir("Symbol|Symbol|Security Name|ETF|Test Issue\nA|B|Corp|N|N", "nasdaq")
        stats = {}
        text = "Symbol|Security Name|ETF|Test Issue\nBRK.B|Berkshire|N|N\nBAD ..|Bad Corp|N|N\nUPPER|Good Corp|N|N"
        self.assertEqual([x[0] for x in m.parse_symdir(text, "nasdaq", stats)], ["BRK/B", "UPPER"])
        self.assertEqual(stats["directory:nasdaq"]["malformed"], 1)

    def test_listing_conflict_is_never_counted_as_unique_coverage(self):
        with patch.object(m, "fetch", side_effect=[[screen("X"), screen("DUP")], [screen("DUP"), screen("NY")], [screen("AM")]]), \
             patch.object(m, "symdir", return_value=[listed("DUP", "nasdaq"), listed("X", "nasdaq"), listed("FALL", "nyse")]):
            rows = m.scan()
        self.assertEqual([x[0] for x in rows], ["X", "NY", "AM", "FALL"])
        self.assertEqual(m.coverage["conflicting_tickers"], 1)
        self.assertEqual(m.coverage["unique_admitted"], 4)
        self.assertEqual(m.coverage["unique_admitted_by_source_exchange"]["directory:nyse"]["unique_admitted"], 1)
        self.assertIsNone(m.coverage["market_denominator"])
        self.assertFalse(m.coverage["complete_market_verified"])

    def test_primary_count_distinguishes_type_and_missing_metadata(self):
        source_rows = [screen("N"), {"symbol": "NY", "marketCap": "nan", "sector": ""}, {"symbol": "BAD !"}]
        with patch.object(m, "fetch", side_effect=[source_rows, [screen("B")], [screen("C")]]), \
             patch.object(m, "symdir", return_value=[]):
            rows = m.scan()
        self.assertEqual(len(rows), 4)
        self.assertEqual(m.coverage["sources"]["screener:nasdaq"]["type_unverified_admitted"], 2)
        self.assertEqual(m.coverage["sources"]["screener:nasdaq"]["missing_market_cap"], 1)
        self.assertEqual(m.coverage["sources"]["screener:nasdaq"]["missing_sector"], 1)
        self.assertEqual(m.coverage["sources"]["screener:nasdaq"]["malformed"], 1)
        self.assertFalse(m.coverage["complete_market_verified"])

    def test_threshold_does_not_establish_a_market_denominator(self):
        with patch.object(m, "fetch", side_effect=[[screen(f"X{i}") for i in range(2999)], [screen("NY")], [screen("AM")]]), \
             patch.object(m, "symdir") as directory:
            self.assertEqual(len(m.scan()), 3001)
        directory.assert_not_called()
        self.assertIsNone(m.coverage["market_denominator"])
        self.assertFalse(m.coverage["complete_market_verified"])
        self.assertEqual(m.coverage["unique_admitted"], 3001)

    def test_directory_origin_is_exact_and_resets_per_scan(self):
        with patch.object(m, "fetch", side_effect=[[{"symbol": "PRIMARY"}], [screen("NY")], [screen("AM")]]), \
             patch.object(m, "symdir", return_value=[listed("FALL")]):
            rows = m.scan()
        by_symbol = {row[0]: row for row in rows}
        self.assertFalse(m.is_directory_row(by_symbol["PRIMARY"]))
        self.assertTrue(m.is_directory_row(by_symbol["FALL"]))
        self.assertFalse(m.is_directory_row(listed("FALL", "amex")))
        self.assertFalse(m.is_directory_row(listed("UNKNOWN")))
        changed = by_symbol["FALL"][:]
        changed[5] = 99
        self.assertFalse(m.is_directory_row(changed))
        with patch.object(m, "fetch", side_effect=[[screen("N")], [screen("NY")], [screen("AM")]]), \
             patch.object(m, "symdir", return_value=[]):
            m.scan()
        self.assertFalse(m.is_directory_row(by_symbol["FALL"]))


if __name__ == "__main__":
    unittest.main()
