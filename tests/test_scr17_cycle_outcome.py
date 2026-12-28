import unittest
from datetime import datetime, timezone
from collectors.scr17_cycle_outcome import reduce_cycle


def t(h, m, s=0):
    return int(datetime(2026, 12, 28, h, m, s, tzinfo=timezone.utc).timestamp())


def member(ticker, n):
    return {"ticker":ticker, "instrument_id":f"example:synthetic{n}",
            "mic":"XNAS", "currency":"USD", "verified":True}


A, B, C = member("ZZAA", 1), member("ZZBB", 2), member("ZZCC", 3)
COHORTS = {"portfolio":{"state":"ready","members":[A]},
           "watchlist":{"state":"ready","members":[A, B]},
           "selected":{"state":"ready","members":[C]}}
PERIODS = {"portfolio":60,"watchlist":120,"selected":300}


def clock(m, *, provider="finnhub_quote", src=None, received=None, started=None):
    src = t(15,0,10) if src is None else src
    return {**{k:m[k] for k in ("ticker","instrument_id","mic","currency")},
            "source_at":src,"source_at_kind":"provider_quote_timestamp" if provider=="finnhub_quote" else "interval_start",
            "received_at":t(15,0,20) if received is None else received,
            "request_started_at":t(15,0) if started is None else started,
            "session":"regular","source_day":"2026-12-28",
            "bar_end_exclusive":None if provider=="finnhub_quote" else src+60}


def result(m, proof, **kwargs):
    return {"cycle_id":"synthetic-cycle", "instrument_id":m["instrument_id"],
            "request_count":1, "proof":proof, **kwargs}


class OfflineOutcome(unittest.TestCase):
    def run_cycle(self, rows, **kwargs):
        # Test-only independent verifier stand-in; not provider proof.
        def verify(provider, target, raw, cutoff):
            if type(raw) is not dict:
                raise ValueError("unverified")
            return raw
        args = dict(provider="finnhub_quote",cycle_id="synthetic-cycle",
                    started_at=t(15,0),finished_at=t(15,0,30),deadline=t(15,1),
                    periods=PERIODS,remaining_requests=2,max_batch=2,verify=verify)
        previous=kwargs.pop("previous",{})
        attempts=kwargs.pop("attempts",{})
        return reduce_cycle(COHORTS,attempts,previous,rows,**dict(args,**kwargs))

    def test_success_overlap_budget_and_missing(self):
        r=self.run_cycle([result(A,clock(A))])
        self.assertEqual(r["coverage"]["unique_members"],3)
        self.assertEqual(r["coverage"]["deferred_due"],1)
        self.assertEqual(r["coverage"]["accepted"],1)
        self.assertEqual(r["coverage"]["no_result"],1)
        self.assertEqual(r["observation_due_at"][A["instrument_id"]],t(15,1,20))
        self.assertIsNone(r["observation_due_at"][B["instrument_id"]])
        self.assertFalse(r["cadence_guaranteed"])
        self.assertFalse(r["coverage"]["request_accounting_complete"])

    def test_wrong_budget_scope_duplicate_or_cycle_blocks(self):
        for rows in ([result(C,clock(C))], [result(A,clock(A)),result(A,clock(A))],
                     [result(A,clock(A),request_count=2)], [result(A,clock(A),cycle_id="old")],
                     [result(A,clock(A)),result(B,clock(B)),result(C,clock(C))]):
            with self.subTest(rows=rows):
                self.assertEqual(self.run_cycle(rows)["state"],"blocked")

    def test_invalid_identity_receipt_session_no_success(self):
        for patch in ({"ticker":"ZZXX"}, {"mic":"XNYS"}, {"currency":"EUR"},
                      {"instrument_id":B["instrument_id"]}, {"source_day":"2026-12-27"},
                      {"session":"post"}, {"received_at":t(15,0,40)},
                      {"source_at_kind":"interval_start"}, {"bar_end_exclusive":t(15,0,30)},
                      {"price":10}, {"source_at":t(14,59,1)}):
            with self.subTest(patch=patch):
                r=self.run_cycle([result(A,{**clock(A),**patch})])
                self.assertEqual(r["coverage"]["accepted"],0)
                self.assertIsNone(r["observation_due_at"][A["instrument_id"]])

    def test_failed_and_unverified_not_advance(self):
        p=clock(A,src=t(14,59,40),received=t(14,59,50),started=t(14,59,30))
        prev={A["instrument_id"]:p}
        r=self.run_cycle([result(A,None),result(B,"verified")],previous=prev)
        self.assertEqual(r["coverage"]["failed"],2)
        self.assertEqual(r["accepted_clocks"],prev)
        self.assertEqual(r["observation_due_at"][A["instrument_id"]],t(15,0,50))

    def test_replay_with_new_receipt_does_not_advance(self):
        p=clock(A,src=t(14,59,50),received=t(14,59,55),started=t(14,59,40))
        r=self.run_cycle([result(A,clock(A,src=t(14,59,50)))],previous={A["instrument_id"]:p})
        self.assertEqual(r["outcomes"][A["instrument_id"]],"replayed-or-out-of-order")
        self.assertEqual(r["accepted_clocks"][A["instrument_id"]],p)

    def test_wrong_cycle_receipt_not_enough(self):
        r=self.run_cycle([result(A,clock(A,started=t(14,59,59)))])
        self.assertEqual(r["outcomes"][A["instrument_id"]],"wrong-cycle")

    def test_deadline_and_invalid_previous(self):
        self.assertEqual(self.run_cycle([],deadline=t(15,0,29))["state"],"blocked")
        self.assertEqual(self.run_cycle([],previous={A["instrument_id"]:clock(A)})["state"],"blocked")

    def test_minute_interval_distinct(self):
        bar=clock(A,provider="yahoo_minute",src=t(14,59))
        r=self.run_cycle([result(A,bar)],provider="yahoo_minute")
        self.assertEqual(r["coverage"]["accepted"],1)
        self.assertEqual(self.run_cycle([result(A,bar)])["coverage"]["accepted"],0)
        self.assertEqual(self.run_cycle([result(A,clock(A))],provider="yahoo_minute")["coverage"]["accepted"],0)
        for patch in ({"source_at":t(14,59,1)},{"bar_end_exclusive":t(15,0,1)},
                      {"bar_end_exclusive":None}):
            self.assertEqual(self.run_cycle([result(A,{**bar,**patch})],provider="yahoo_minute")["coverage"]["accepted"],0)

    def test_session_transition_and_stale_at_finish(self):
        close=clock(A,src=t(20,59,50),received=t(20,59,55),started=t(20,59,40))
        r=self.run_cycle([result(A,close)],started_at=t(20,59,40),
                         finished_at=t(21,0,5),deadline=t(21,0,10))
        self.assertEqual(r["outcomes"][A["instrument_id"]],"stale-or-session-changed")
        # Source and receipt were valid but the finished cycle is too late.
        r=self.run_cycle([result(A,clock(A))],finished_at=t(15,1,11),deadline=t(15,2))
        self.assertEqual(r["outcomes"][A["instrument_id"]],"stale-or-session-changed")

    def test_attempt_not_same_as_observation(self):
        r=self.run_cycle([result(B,clock(B))],attempts={
            A["instrument_id"]:{"ticker":A["ticker"],"mic":A["mic"],"attempted_at":t(15,0)}})
        self.assertEqual(r["coverage"]["accepted"],1)
        self.assertIsNone(r["observation_due_at"][A["instrument_id"]])
        self.assertNotIn(A["instrument_id"],r["outcomes"])


if __name__ == "__main__":
    unittest.main()
