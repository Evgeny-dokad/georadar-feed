"""DATA-01 US equity cash indices, exact existing synthetic source path."""
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from test_cc02_indices_feed import q, Series

DAY = "2026-12-28"
RECEIPT = "2026-12-28T18:00:00Z"
DAYS = ["2026-12-18", "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", DAY]
CASH = {"^IXIC", "^GSPC", "^DJI", "^RUT", "^SOX"}


def provider(symbols, **kwargs):
    return {s: {"Close": Series([100, 105, 110, 115, 120, 125], DAYS)} for s in symbols}


class Data01CashIndexTest(unittest.TestCase):
    def result(self, download=provider, receipt=RECEIPT):
        ny = datetime.fromisoformat(receipt.replace("Z", "+00:00")).astimezone(q.NY)
        with patch.object(q, "utcnow", return_value=receipt), patch.object(q, "missing", []), patch.object(q, "errors", []), patch.object(q.yf, "download", side_effect=download, create=True) as fetch:
            out = q.index_changes(ny)
            return out, list(q.missing), list(q.errors), fetch.call_args_list

    def test_existing_batch_exact_cash_passports(self):
        out, missing, errors, calls = self.result()
        self.assertEqual(len(calls), 1)
        self.assertEqual(list(calls[0].args[0]), list(q.INDICES.values()))
        self.assertEqual(calls[0].kwargs["interval"], "1d")
        self.assertEqual(set(s for s in q.INDICES.values() if s in CASH), CASH)
        for name, symbol in q.INDICES.items():
            x = out[name]
            if symbol in CASH:
                self.assertEqual(x["v"], 125)
                self.assertEqual(x["chg"], 4.167)
                self.assertEqual(x["chg5"], 25)
                self.assertEqual(x["symbol"], symbol)
                self.assertEqual(x["source_at"], DAY); self.assertEqual(x["bar_date"], DAY)
                self.assertEqual(x["source_at_kind"], "bar_date")
                self.assertEqual(x["received_at"], RECEIPT)
                self.assertEqual(x["src"], "Yahoo Finance (daily bars, delayed)")
                self.assertEqual(x["url"], "https://finance.yahoo.com/quote/" + symbol)
                self.assertEqual(x["bar_state"], "current_day_daily_aggregate")
                self.assertEqual(x["return_basis"], "delayed_current_daily_aggregate_vs_prior_daily_bar")
                self.assertFalse(any(k in x for k in ("ts", "session", "kind", "live")))
            else:
                # Different/unproved session calendars: preserve the exact
                # provider date/value/receipt, with no guessed 1d/5d horizon.
                self.assertEqual(x["v"],125); self.assertEqual(x["source_at"],DAY)
                self.assertEqual(x["bar_date"],DAY); self.assertEqual(x["received_at"],RECEIPT)
                self.assertEqual(x["bar_state"],"provider_daily_bar_unverified_session")
                self.assertEqual(x["return_basis"],"unavailable_unverified_session_calendar")
                self.assertEqual(x["url"],"https://finance.yahoo.com/quote/"+symbol)
                self.assertIn("session unverified",x["src"]); self.assertIn("not real-time",x["src"])
                self.assertIsNone(x["chg"]); self.assertNotIn("chg5",x)
                self.assertFalse(any(k in x for k in ("ts","session","kind","live")))
        self.assertEqual(missing, []); self.assertEqual(errors, [])

    def test_missing_sessions_do_not_become_returns(self):
        def gap(symbols, **kwargs):
            rows = provider(symbols, **kwargs)
            rows["^IXIC"]["Close"] = Series([100,105,110,115,120,125],
                ["2026-12-17","2026-12-18","2026-12-21","2026-12-22","2026-12-24",DAY])
            rows["^GSPC"]["Close"] = Series([100,105,110,115,120,125],
                ["2026-12-17","2026-12-18","2026-12-21","2026-12-22","2026-12-23",DAY])
            rows["^SOX"]["Close"] = Series([100,105,110,115,"120",125], DAYS)
            return rows
        out, _, errors, _ = self.result(gap)
        self.assertEqual(out["Nasdaq"]["chg"], 4.167)
        self.assertNotIn("chg5", out["Nasdaq"])
        for name in ("S&P 500", "SOX"):
            self.assertIsNone(out[name]["chg"])
            self.assertNotIn("chg5", out[name])
        self.assertTrue(errors)
        self.assertEqual(out["Russell 2000"]["chg5"], 25)

    def test_invalid_labels_and_values_fail_closed(self):
        for bad in (["2026-12-24","2026-12-25"],["2026-12-24","2026-12-29"],
                    [DAY,DAY],["2026-12-24",DAY+"T15:30:00"],
                    [DAY,"2026-12-24"]):
            def change(symbols, **kwargs):
                rows = provider(symbols, **kwargs)
                rows["^SOX"]["Close"] = Series([100,125],bad)
                return rows
            with self.subTest(bad=bad):
                out, missing, _, _ = self.result(change)
                self.assertNotIn("SOX",out); self.assertIn("^SOX",missing)
        for price in ("125", True, float("inf"), 0):
            def change(symbols, **kwargs):
                rows=provider(symbols, **kwargs)
                rows["^IXIC"]["Close"] = Series([100,price],["2026-12-24",DAY])
                return rows
            with self.subTest(price=price):
                out, missing, _, _=self.result(change)
                self.assertNotIn("Nasdaq",out); self.assertIn("^IXIC",missing)

    def test_preopen_today_rejected_and_prior_bar_distinct(self):
        out, missing, _, _ = self.result(receipt="2026-12-28T14:00:00Z")
        self.assertFalse(CASH.intersection(x["symbol"] for x in out.values()))
        self.assertTrue(CASH.issubset(set(missing)))
        def previous(symbols, **kwargs):
            return {s: {"Close": Series([115,120],["2026-12-23","2026-12-24"])} for s in symbols}
        out, missing, _, _ = self.result(previous, "2026-12-28T14:00:00Z")
        self.assertFalse(CASH.intersection(missing))
        self.assertEqual(out["Nasdaq"]["bar_state"],"prior_session_daily_bar")
        self.assertEqual(out["Nasdaq"]["source_at"],"2026-12-24")
        self.assertEqual(out["Nasdaq"]["return_basis"],"delayed_prior_session_daily_bars")
        # After close, same-day aggregate still does not certify a final close.
        out, _, _, _ = self.result(receipt="2026-12-28T22:00:00Z")
        self.assertEqual(out["S&P 500"]["bar_state"],"current_day_daily_aggregate")

    def test_failed_existing_batch_marks_all_cash_symbols(self):
        def bad(*args, **kwargs):
            raise RuntimeError("synthetic provider failure")
        out, missing, errors, calls = self.result(bad)
        self.assertEqual(out,{})
        self.assertEqual(set(q.INDICES.values()),set(missing))
        self.assertTrue(errors); self.assertEqual(len(calls),1)


    def test_noncash_reported_value_survives_unknown_session_no_horizon(self):
        def one(symbols, **kwargs):
            rows=provider(symbols, **kwargs)
            # A reported date that the equity calendar closes is not used
            # as evidence of a trade or session; keep its source label only.
            rows["^VIX"]["Close"]=Series([17.25],["2026-12-25"])
            rows["^TNX"]["Close"]=Series([4.125],["2026-12-24"])
            rows["DX-Y.NYB"]["Close"]=Series([100.25],["2026-12-27"])
            rows["GC=F"]["Close"]=Series([2000,2100],["2026-12-18",DAY])
            rows["BZ=F"]["Close"]=Series([75,80],["2026-12-22",DAY])
            return rows
        out, missing, _, calls=self.result(one)
        self.assertEqual(len(calls),1)
        for name,value,label in [("VIX",17.25,"2026-12-25"),("US10Y",4.125,"2026-12-24"),("DXY",100.25,"2026-12-27"),
                                 ("Gold",2100,DAY),("Brent",80,DAY)]:
            with self.subTest(name=name):
                x=out[name]
                self.assertEqual(x["v"],value); self.assertEqual(x["bar_date"],label)
                self.assertEqual(x["source_at"],label); self.assertEqual(x["received_at"],RECEIPT)
                self.assertIsNone(x["chg"]); self.assertNotIn("chg5",x)
                self.assertEqual(x["bar_state"],"provider_daily_bar_unverified_session")
                self.assertEqual(x["return_basis"],"unavailable_unverified_session_calendar")
        self.assertFalse((set(q.INDICES.values())-CASH) & set(missing))

    def test_noncash_invalid_labels_and_value_refused_without_cash_calendar(self):
        for dates,values in [([DAY,"2026-12-29"],[17,18]),([DAY,DAY],[17,18]),
                             ([DAY,"2026-12-24"],[17,18]),([DAY+"T14:00:00"],[17]),
                             ([DAY],["17"]),([DAY],[True]),([DAY],[float("inf")]),([DAY],[0])]:
            def bad(symbols, **kwargs):
                rows=provider(symbols,**kwargs)
                rows["^VIX"]["Close"]=Series(values,dates)
                return rows
            with self.subTest(dates=dates,values=values):
                out, missing, _, _=self.result(bad)
                self.assertNotIn("VIX",out); self.assertIn("^VIX",missing)

    def test_noncash_daily_label_not_shifted_to_cash_timezone(self):
        def aware(symbols, **kwargs):
            rows=provider(symbols,**kwargs)
            rows["GC=F"]["Close"]=Series([2100],["2026-12-28T00:00:00+09:00"])
            return rows
        out,_,_,_=self.result(aware)
        self.assertEqual(out["Gold"]["source_at"],DAY)
        self.assertEqual(out["Gold"]["received_at"],RECEIPT)
        self.assertIsNone(out["Gold"]["chg"])
        # The existing ETF path is unchanged in this independent branch.
        with patch.object(q,"utcnow",return_value=RECEIPT),patch.object(q.yf,"download",side_effect=provider,create=True):
            etf=q.batch_changes(["XLF"])["XLF"]
        self.assertEqual(etf["chg"],4.167);self.assertEqual(etf["chg5"],25)


if __name__ == "__main__":
    unittest.main()
