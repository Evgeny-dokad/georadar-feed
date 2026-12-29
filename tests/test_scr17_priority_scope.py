import unittest
from collectors.scr17_priority_scope import plan_batch

def row(t, id_=None, mic="XNAS"):
    return dict(ticker=t, instrument_id=id_ or "demo:"+t, mic=mic, currency="USD", verified=True)

def ready(*members): return {"state":"ready", "members":list(members)}

def scope(p=(), w=(), s=()):
    return dict(portfolio=ready(*p), watchlist=ready(*w), selected=ready(*s))

def run(c, a=None, **overrides):
    kw=dict(now=1000, periods=dict(portfolio=60, watchlist=120, selected=240),
            remaining_requests=8, max_batch=3, requests_per_symbol=2)
    kw.update(overrides)
    return plan_batch(c, {} if a is None else a, **kw)

class PriorityScopeTests(unittest.TestCase):
    def test_empty_and_missing_distinct(self):
        self.assertEqual(run(scope())["state"],"empty")
        c=scope(); del c["selected"]
        self.assertEqual(run(c)["cohorts"]["selected"],"missing")
        self.assertEqual(run(c)["state"],"blocked")

    def test_dedup_membership_priority_and_cost(self):
        c=scope((row("MOCKA"),row("MOCKA")),(row("MOCKA"),row("MOCKB")),(row("MOCKC"),))
        x=run(c)
        self.assertEqual([r["ticker"] for r in x["batch"]],["MOCKA","MOCKB","MOCKC"])
        self.assertEqual(x["batch"][0]["memberships"],["portfolio","watchlist"])
        self.assertEqual(x["coverage"]["unique_members"],3)
        self.assertEqual(x["coverage"]["request_cost"],6)
        self.assertFalse(x["cadence_guaranteed"])

    def test_invalid_does_not_become_empty(self):
        for bad in [row("mock"), row("MOCK.."), row("MOCK-"), row("MOCK",mic="OTHER"),
                    row("MOCK","ticker:MOCK"), dict(row("MOCK"),verified=False)]:
            x=run(scope((bad,)))
            self.assertEqual(x["state"],"blocked")
            self.assertEqual(x["cohorts"]["portfolio"],"invalid")

    def test_conflicting_ticker_or_identifier(self):
        self.assertEqual(run(scope((row("MOCKA"),),(row("MOCKA","demo:OTHER"),)))["reason"],"identity-conflict")
        self.assertEqual(run(scope((row("MOCKA"),),(row("MOCKB","demo:MOCKA"),)))["reason"],"identity-conflict")

    def test_rotation_oldest_due_beats_priority(self):
        c=scope((row("MOCKA"),),(row("MOCKB"),),(row("MOCKC"),))
        a={}
        seen=[]
        for now in [1000,1070,1140]:
            r=run(c,a,now=now,max_batch=1)
            item=r["batch"][0];seen.append(item["ticker"])
            a[item["instrument_id"]]=dict(ticker=item["ticker"],mic=item["mic"],attempted_at=now)
        self.assertEqual(seen,["MOCKA","MOCKB","MOCKC"])

    def test_zero_budget_and_due_coverage(self):
        x=run(scope((row("MOCKA"),), (row("MOCKB"),)),remaining_requests=1)
        self.assertEqual(x["batch"],[])
        self.assertEqual(x["coverage"]["deferred_due"],2)
        self.assertEqual(x["coverage"]["next_due_at_if_attempted"],1000)

    def test_not_due_and_next_deadline(self):
        c=scope((row("MOCKA"),))
        a={"demo:MOCKA":{"ticker":"MOCKA","mic":"XNAS","attempted_at":990}}
        x=run(c,a)
        self.assertEqual(x["coverage"]["not_due"],1)
        self.assertEqual(x["coverage"]["next_due_at_if_attempted"],1050)

    def test_invalid_clock_and_identity_reuse(self):
        c=scope((row("MOCKA"),))
        for r in [{"ticker":"OTHER","mic":"XNAS","attempted_at":990},
                  {"ticker":"MOCKA","mic":"XNAS","attempted_at":1001}]:
            self.assertEqual(run(c,{"demo:MOCKA":r})["reason"],"attempt-conflict")
        self.assertEqual(run(c,{"demo:OTHER":{}})["reason"],"attempt-envelope")
        self.assertEqual(run(c,remaining_requests=True)["reason"],"budget-or-policy")

    def test_irrelevant_input_rejected(self):
        c=scope(); c["universe"]=ready(row("MOCKZ"))
        self.assertEqual(run(c)["reason"],"cohort-envelope")

if __name__=="__main__": unittest.main()
