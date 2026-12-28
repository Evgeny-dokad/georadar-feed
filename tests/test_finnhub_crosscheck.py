import copy
import json
import unittest
from datetime import datetime
from collectors.finnhub_crosscheck import quote_preview, compare, permit_request, request_url

NOW = "2026-12-28T15:31:02Z"
AT = "2026-12-28T15:30:50Z"
REC = "2026-12-28T15:30:57Z"
START = "2026-12-28T15:30:55Z"
TICK = "TEST"

def epoch(s):
    return int(datetime.fromisoformat(s.replace("Z","+00:00")).timestamp())

def raw(**updates):
    q={"c":101.0,"o":100.0,"h":102.0,"l":99.0,"pc":100.0,"d":1,"dp":1,"t":epoch(AT)}
    q.update(updates)
    return json.dumps(q).encode()

def envelope(**updates):
    d={"http_status":200,"requested_symbol":TICK,"request_url":request_url(TICK),
       "response_url":request_url(TICK),"requested_at":START,"received_at":REC}
    d.update(updates)
    return d

def listing(**updates):
    x={"verified":True,"ticker":TICK,"finnhub_symbol":TICK,"instrument_id":"registry:mock-security",
       "currency":"USD","mic":"XNAS","type":"equity","observed_at":"2026-12-28T14:00:00Z",
       "source_url":"https://www.nasdaq.com/example"}
    x.update(updates);return x

def primary(**updates):
    x={"verified":True,"ticker":TICK,"instrument_id":"registry:mock-security","currency":"USD",
       "mic":"XNAS","type":"equity","source":"independent_trade_feed","source_at":AT,
       "source_at_kind":"trade_timestamp","received_at":REC,"session":"regular","price":101.1}
    x.update(updates);return x

def prior(**updates):
    x={"verified":True,"ticker":TICK,"instrument_id":"registry:mock-security","currency":"USD",
       "mic":"XNAS","basis":"regular_close","bar_date":"2026-12-24","source":"independent_close",
       "source_at":"2026-12-24T18:00:00Z","received_at":"2026-12-24T18:01:00Z","price":100}
    x.update(updates);return x

class FinnhubPreview(unittest.TestCase):
    def sample(self,r=None,e=None,l=None,now=NOW,prior=None):
        return quote_preview(raw() if r is None else r,envelope() if e is None else e,
                             listing() if l is None else l,now,prior)

    def test_valid_receipt_no_live_or_inferred_previous_close(self):
        x=self.sample()
        self.assertEqual((x["source_at"],x["received_at"],x["session"],x["source_day"]),(AT,REC,"regular","2026-12-28"))
        self.assertEqual(x["age_seconds"],12)
        self.assertFalse(x["live"])
        self.assertEqual(x["provider_previous_close"],"100.0")
        self.assertIsNone(x["prev_close_date"])
        self.assertEqual(len(x["response_sha256"]),64)
        self.assertNotIn("token",x["source_url"])

    def test_zero_nan_negative_missing_ms_future_stale(self):
        for q in (raw(c=0),raw(c=-1),raw(c=float("nan")),raw(c="101"),
                  raw(t=0),raw(t="123"),raw(t=epoch(AT)*1000),
                  raw(t=epoch("2026-12-28T15:31:00Z")),raw(t=epoch("2026-12-28T15:29:00Z")),b'{}'):
            with self.subTest(q=q):
                with self.assertRaises(ValueError):self.sample(r=q)

    def test_response_binding_http_no_credentials_or_redirect(self):
        for e in (envelope(http_status=429),envelope(http_status=401),envelope(requested_symbol="OTHER"),
                  envelope(response_url=request_url(TICK)+"&token=not-an-actual-secret"),
                  envelope(request_url="https://example.invalid/quote"),envelope(response_url=request_url("OTHER")),
                  envelope(requested_at="2026-12-28T15:31:00Z"),envelope(received_at="2026-12-28T15:31:03Z")):
            with self.assertRaises(ValueError):self.sample(e=e)
        self.assertRaises(ValueError,request_url,"TEST&token=x")
        self.assertNotIn("token",request_url(TICK))

    def test_listing_rejects_unknown_and_conflicts(self):
        for l in (listing(verified=False),listing(instrument_id="ticker:TEST"),listing(mic=None),listing(mic="OTCM"),
                  listing(currency="EUR"),listing(type="ETF"),listing(ticker="OTHER"),
                  listing(finnhub_symbol="OTHER"),listing(observed_at="2026-12-27T14:00:00Z"),
                  listing(observed_at=REC),listing(source_url="https://finnhub.io/test"),
                  listing(source_url="https://www.nasdaq.com?token=x")):
            with self.assertRaises(ValueError):self.sample(l=l)

    def test_duplicate_keys_unknown_fields_bad_ohlc_change(self):
        for q in (b'{"c":1,"c":2}',raw(ticker="OTHER"),raw(h=90),raw(l=101),raw(d=5),raw(dp=0)):
            with self.assertRaises(ValueError):self.sample(r=q)

    def test_prior_close_requires_separate_dated_evidence(self):
        self.assertEqual(self.sample(prior=prior())["prev_close_date"],"2026-12-24")
        for p in (prior(bar_date="2026-12-25"),prior(price=99),prior(mic="XNYS"),
                  prior(source_at="2026-12-24T21:00:00Z"),prior(received_at="2026-12-29T00:00:00Z"),
                  prior(verified=False),prior(basis="intraday")):
            with self.assertRaises(ValueError):self.sample(prior=p)

    def test_closed_or_boundary_transition_rejected(self):
        def scenario(at,now):
            return self.sample(r=raw(t=epoch(at)), e=envelope(requested_at=at,received_at=at),
                               l=listing(observed_at=at),now=now)
        for at,now in (("2026-12-25T15:30:50Z","2026-12-25T15:31:02Z"),
                       ("2026-12-24T17:59:55Z","2026-12-24T18:00:02Z"),
                       ("2028-01-03T15:30:50Z","2028-01-03T15:31:02Z")):
            with self.assertRaises(ValueError):scenario(at,now)
        self.assertEqual(scenario("2026-12-28T21:15:00Z","2026-12-28T21:15:10Z")["session"],"post")

    def cmp(self,p):
        return compare(raw(),envelope(),listing(),p,NOW)

    def test_comparison_only_same_identity_time_session(self):
        self.assertEqual(self.cmp(primary())["state"],"within_tolerance")
        self.assertEqual(self.cmp(primary(price=125))["state"],"price_conflict")
        self.assertFalse(self.cmp(primary())["live"])
        self.assertEqual(self.cmp(primary(mic="XNYS"))["state"],"identity_conflict")
        self.assertEqual(self.cmp(primary(source_at_kind="bar_date",source_at="2026-12-28"))["state"],"not_comparable")
        self.assertEqual(self.cmp(primary(source_at="2026-12-28T15:30:20Z"))["state"],"not_comparable")
        self.assertEqual(self.cmp(primary(verified=False))["state"],"unverified_primary")
        self.assertEqual(self.cmp(primary(source="Finnhub /quote"))["state"],"unverified_primary")
        self.assertEqual(self.cmp(primary(received_at="2026-12-28T15:31:03Z"))["state"],"not_comparable")

    def test_quota_gate_is_conservative_and_explicit(self):
        self.assertTrue(permit_request([],NOW,60))
        self.assertFalse(permit_request([],NOW,61))
        self.assertFalse(permit_request([],NOW,0))
        self.assertFalse(permit_request([NOW],NOW,60))
        self.assertFalse(permit_request(["2026-12-28T15:30:02Z"]*60,NOW,60))
        self.assertTrue(permit_request(["2026-12-28T15:30:01Z"]*60,NOW,60))
        self.assertFalse(permit_request(["2026-12-28T15:30:50Z"]*3,NOW,3))
        self.assertFalse(permit_request(["2026-12-28T15:31:03Z"],NOW,60))
        self.assertFalse(permit_request(["bad"],NOW,60))

if __name__=="__main__": unittest.main()
