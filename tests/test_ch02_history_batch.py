"""CH-02 private batch: actual producer with offline frames, no network/DB."""
import io
import unittest
from datetime import date, datetime, timezone
from types import SimpleNamespace
from collectors import ch02_history_batch as b, ch02_daily_history as c
from test_ch02_daily_history import frame, META, NOW, START


def scope(portfolio=(), watchlist=(), *, unknown=False):
    def section(rows, state="confirmed"):
        return {"state": state, "members": [{"ticker": t, "mic": m} for t, m in rows]}
    return {"schema": 1, "portfolio": section(portfolio),
            "watchlist": section(watchlist, "unavailable" if unknown else "confirmed")}


def producer(calls, failing=()):
    def collect(ticker, start, clock):
        calls.append(ticker)
        if ticker in failing:
            raise RuntimeError("do not echo provider details")
        class T:
            _price_history = SimpleNamespace(_history_metadata={**META, "symbol": ticker})
            def history(self, **kwargs):
                return frame()
        yf = SimpleNamespace(__version__="1.8.0", Ticker=lambda _: T())
        return c.collect(ticker, start, clock=clock, yf_module=yf)
    return collect


class TestBatch(unittest.TestCase):
    def run_batch(self, inp, failing=()):
        calls = []
        result = b.prepare(inp, START, clock=lambda: NOW, collector=producer(calls, failing))
        return result, calls

    def test_union_exact_schema_and_known_mic(self):
        result, calls = self.run_batch(scope([("KO", "XNYS")], [("KO", None), ("IBM", "XNYS")]))
        self.assertEqual(calls, ["IBM", "KO"])
        self.assertEqual((result["state"], result["requested"], result["prepared"], result["writes"], result["live"]), ("ready", 2, 2, 0, False))
        self.assertEqual(result["documents"]["KO"], c.build("KO", START, date(2026,12,28), NOW, frame(), META))
        self.assertEqual(result["documents"]["IBM"]["coverage_to"], "2026-12-24")
        self.assertTrue(all(x["bar_date"] < result["requested_before"] for x in result["documents"]["IBM"]["rows"]))

    def test_watchlist_unknown_not_empty(self):
        result, calls = self.run_batch(scope([("KO", None)], unknown=True))
        self.assertEqual((result["state"], result["scope_unknown"], calls), ("partial", ["watchlist"], ["KO"]))
        self.assertEqual(self.run_batch(scope())[0]["state"], "blocked")

    def test_scope_conflict_duplicate_and_malformed_before_network(self):
        bad = [
            scope([("KO", "XNYS")], [("KO", "XNAS")]),
            scope([("KO", None), ("KO", None)]),
            scope([("../KO", None)]),
            scope([("KO", "US")]),
            scope([("KO", True)]),
            scope([("KO", None)], [("IBM", None)], unknown=True),
            {"schema":1, "portfolio":{"state":"confirmed","members":[]}},
        ]
        for inp in bad:
            with self.subTest(inp=inp):
                calls = []
                with self.assertRaises(ValueError):
                    b.prepare(inp, START, clock=lambda: NOW, collector=producer(calls))
                self.assertEqual(calls, [])

    def test_maximum_unique_and_no_extra_members(self):
        tickers = [("T"+str(i), None) for i in range(50)]
        result, calls = self.run_batch(scope(tickers[:25], tickers[25:]))
        self.assertEqual((len(calls), result["prepared"]), (50, 50))
        with self.assertRaises(ValueError):
            self.run_batch(scope(tickers[:25], tickers[25:]+[("Z",None)]))

    def test_listing_conflict_and_single_source_failure_do_not_poison_valid(self):
        result, calls = self.run_batch(scope([("AAA", "XNAS"), ("BBB", None), ("KO", "XNYS")]), ["BBB"])
        self.assertEqual(calls, ["AAA", "BBB", "KO"])
        self.assertEqual(result["state"], "partial")
        self.assertEqual(set(result["documents"]), {"KO"})
        self.assertEqual(result["blocked"], {"AAA":"listing-conflict", "BBB":"collection-or-validation-failed"})

    def test_budget_stops_and_no_retries(self):
        result, calls = self.run_batch(scope([("A", None), ("B", None), ("C",None), ("D",None)]), ["A","B","C"])
        self.assertEqual(calls, ["A","B","C"])
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(result["blocked"]["D"], "provider-failure-budget")
        self.assertEqual(result["documents"], {})

    def test_date_rollover_refuses_later_payload(self):
        times = iter([NOW, NOW, datetime(2026,12,29,6,tzinfo=timezone.utc)])
        def collect(ticker, start, clock):
            return c.build(ticker, start, date(2026,12,28), NOW, frame(), META)
        result = b.prepare(scope([("KO", None)]), START, clock=lambda:next(times), collector=collect)
        self.assertEqual(result["blocked"], {"KO":"exchange-date-changed"})
        self.assertEqual(result["documents"], {})

    def test_input_limit_and_duplicates(self):
        for inp in (b'{"schema":1,"schema":1}', b'{"schema":NaN}', b' '* (b.MAX_INPUT+1)):
            with self.assertRaises(ValueError):
                b.read_scope(io.BytesIO(inp))

    def test_calendar_gate(self):
        with self.assertRaises(ValueError):
            b.prepare(scope([("KO",None)]), date(2025,12,31), clock=lambda:NOW, collector=producer([]))


if __name__ == "__main__":
    unittest.main()
