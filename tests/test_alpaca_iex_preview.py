"""Synthetic fixtures only; no real Alpaca account, network, key or price."""
import copy
import hashlib
import json
import unittest
from collectors.alpaca_iex_preview import preview

NOW="2026-12-28T15:00:05.123456789Z"
OBS="2026-12-28T15:00:00.123456789Z"
REC="2026-12-28T15:00:02.123456789Z"
SYMBOL="DEMO"
QUOTE={"t":OBS,"ax":"V","ap":12.51,"as":200,"bx":"V","bp":12.49,"bs":100,"c":["R"],"z":"C"}
TRADE={"t":OBS,"x":"V","p":12.50,"s":25,"c":["@"],"i":12727,"z":"C"}
IDENTITY={"schema":"georadar.data09.identity-receipt.v1","kind":"independent_temporal_registry","instrument_id":"registry:fixture-demo","ticker":SYMBOL,"mic":"XNAS","currency":"USD","asset_class":"us_equity","active":True,"verified":True,"valid_from":"2026-12-28","valid_to":"2026-12-29","observed_at":"2026-12-28T14:50:00Z","source_url":"https://www.nasdaq.com/market-activity/stocks/demo"}
ENTITLEMENT={"schema":"georadar.alpaca.entitlement-attestation.v1","feed":"iex","plan":"basic","environment":"production_market_data","access_state":"authorized","verified":True,"checked_at":"2026-12-28T14:50:00Z","evidence_sha256":"a"*64}

def encode(x):return json.dumps(x,separators=(",",":")).encode()
def digest(x):return hashlib.sha256(x).hexdigest()
def fixture(kind="quote",row=None,identity=None,entitlement=None,currency=None,raw=None,receipt=None,ireceipt=None,now=NOW):
    outer=kind+"s"
    envelope={outer:{SYMBOL:copy.deepcopy((QUOTE if kind=="quote" else TRADE) if row is None else row)}}
    if currency is not None:envelope["currency"]=currency
    raw=encode(envelope) if raw is None else raw
    url=f"https://data.alpaca.markets/v2/stocks/{outer}/latest?symbols={SYMBOL}&feed=iex&currency=USD"
    rec=dict(requested_url=url,response_url=url,status=200,content_type="application/json",received_at=REC,sha256=digest(raw))
    if receipt:rec.update(receipt)
    ident=encode(IDENTITY if identity is None else identity)
    ir=dict(received_at="2026-12-28T14:50:01Z",sha256=digest(ident))
    if ireceipt:ir.update(ireceipt)
    return raw,dict(kind=kind,symbol=SYMBOL,receipt=rec,identity_raw=ident,identity_receipt=ir,entitlement=copy.deepcopy(ENTITLEMENT if entitlement is None else entitlement),now=now)
def run(**kw):
    raw,args=fixture(**kw)
    return preview(raw,**args)

class AlpacaIexPreview(unittest.TestCase):
    def test_quote_receipt_and_identity_venue_separation(self):
        r=run(currency="USD")
        self.assertEqual(r["observation"],{"kind":"single_venue_bid_ask","bid_decimal":"12.49","ask_decimal":"12.51","bid_size_shares":100,"ask_size_shares":200})
        self.assertEqual(r["listing_mic"],"XNAS")
        self.assertEqual(r["observation_venue_mic"],"IEXG")
        self.assertEqual(r["observation_at"],OBS)
        self.assertEqual(r["received_at"],REC)
        self.assertEqual(r["response_currency"],"USD")
        self.assertFalse(r["live"]);self.assertFalse(r["nbbo"]);self.assertFalse(r["full_market"])
        self.assertFalse(r["production_ready"]);self.assertFalse(r["portfolio_eligible"]);self.assertFalse(r["automatic_fallback"])
        self.assertFalse(r["authentication_verified"]);self.assertFalse(r["identity_authenticated"]);self.assertFalse(r["receipt_authenticated"])
        self.assertNotIn("price",r);self.assertNotIn("prev_close",r);self.assertNotIn("midpoint",r["observation"])

    def test_trade_reported_only_and_optional_currency(self):
        r=run(kind="trade")
        self.assertEqual(r["observation"]["trade_price_decimal"],"12.5")
        self.assertEqual(r["observation"]["exchange_trade_id"],12727)
        self.assertIsNone(r["response_currency"])
        self.assertEqual(r["requested_currency"],"USD")
        self.assertFalse(r["market_halt_checked"])

    def test_decimal_not_float_rounding(self):
        raw=b'{"trades":{"DEMO":{"t":"2026-12-28T15:00:00.123456789Z","x":"V","p":12.50000001,"s":25,"c":["@"],"i":12727,"z":"C"}}}'
        self.assertEqual(run(kind="trade",raw=raw)["observation"]["trade_price_decimal"],"12.50000001")

    def test_exact_single_symbol_and_no_extra_envelope(self):
        for raw in [
          encode({"quotes":{"OTHER":QUOTE}}),encode({"quotes":{"DEMO":QUOTE,"OTHER":QUOTE}}),
          encode({"quotes":{"DEMO":QUOTE},"test":True}),encode({"quotes":{"DEMO":QUOTE},"currency":"EUR"}),
          encode({"quotes":{"DEMO":QUOTE},"credential":"not-accepted"}),
          b'{"quotes":{"DEMO":{"x":1},"DEMO":{"x":2}}}',
        ]:
            with self.subTest(raw=raw),self.assertRaises(ValueError):run(raw=raw)

    def test_explicit_receipt_url_status_digest(self):
        url="https://data.alpaca.markets/v2/stocks/quotes/latest?symbols=DEMO&feed=iex&currency=USD"
        for change in [
          {"requested_url":url.replace("feed=iex","feed=sip")},{"response_url":url.replace("iex","delayed_sip")},
          {"response_url":url.replace("data.","data.sandbox.")},{"response_url":url.replace("https","http")},
          {"status":401},{"status":403},{"status":429},{"status":206},{"sha256":"0"*64},{"content_type":"text/html"},
        ]:
            with self.subTest(change=change),self.assertRaises(ValueError):run(receipt=change)

    def test_entitlement_shape_not_account_authority(self):
        for change in [
          {"feed":"sip"},{"feed":"delayed_sip"},{"plan":"paid"},{"environment":"sandbox"},
          {"environment":"test"},{"access_state":"unknown"},{"access_state":"denied"},{"verified":False},
          {"checked_at":"2026-12-27T12:00:00Z"},{"checked_at":"2026-12-28T15:00:02Z"},
          {"evidence_sha256":""},{"api_key":"not-accepted"},
        ]:
            with self.subTest(change=change),self.assertRaises(ValueError):run(entitlement={**ENTITLEMENT,**change})

    def test_identity_required_and_not_from_ticker_or_venue(self):
        for change in [
          {"ticker":"OTHER"},{"instrument_id":"ticker:DEMO"},{"instrument_id":"cik:123456"},
          {"instrument_id":"test:DEMO"},{"instrument_id":"alpaca:12345"},{"mic":"IEXG"},{"mic":"OTC"},
          {"currency":"EUR"},{"active":False},{"verified":False},{"asset_class":"crypto"},
          {"source_url":"https://data.alpaca.markets/v2/stocks/demo"},{"source_url":"https://www.sec.gov/edgar/demo"},
          {"source_url":"https://www.nasdaq.com.evil.invalid/demo"},{"source_url":"https://www.nasdaq.com/path?secret=x"},
          {"valid_to":"2026-12-28"},{"valid_from":"2026-12-29"},
          {"observed_at":"2026-12-27T00:00:00Z"},
        ]:
            with self.subTest(change=change),self.assertRaises(ValueError):run(identity={**IDENTITY,**change})
        with self.assertRaises(ValueError):run(ireceipt={"sha256":"0"*64})

    def test_listing_tape_distinct_from_trade_venue(self):
        with self.assertRaisesRegex(ValueError,"listing-tape-mismatch"):run(row={**QUOTE,"z":"A"})
        r=run(identity={**IDENTITY,"mic":"XNYS"},row={**QUOTE,"z":"A"})
        self.assertEqual(r["listing_mic"],"XNYS");self.assertEqual(r["observation_venue_mic"],"IEXG")

    def test_clock_exact_nanos_future_and_stale(self):
        for row,receipt,now in [
          ({**QUOTE,"t":"2026-12-28T15:00:02.123456790Z"},{},NOW),
          ({**QUOTE,"t":"2026-12-28T14:59:34.123456789Z"},{},NOW),
          (QUOTE,{"received_at":"2026-12-28T15:00:05.123456790Z"},NOW),
          (QUOTE,{},"2026-12-28T15:00:17.123456790Z"),
          ({**QUOTE,"t":"2026-12-28"}, {}, NOW),
          ({**QUOTE,"t":"2026-12-28T15:00:00.1234567890Z"}, {}, NOW),
        ]:
            with self.subTest(row=row,receipt=receipt,now=now),self.assertRaises(ValueError):run(row=row,receipt=receipt,now=now)

    def test_calendar_pre_after_holidays_early_and_expired(self):
        scenarios=[
           ("2026-12-28T14:29:55Z","2026-12-28T14:29:56Z","2026-12-28T14:29:57Z"),
           ("2026-12-28T20:59:59Z","2026-12-28T21:00:00Z","2026-12-28T21:00:01Z"),
           ("2026-12-24T17:59:59Z","2026-12-24T18:00:00Z","2026-12-24T18:00:01Z"),
           ("2026-12-25T15:00:00Z","2026-12-25T15:00:01Z","2026-12-25T15:00:02Z"),
           ("2026-12-27T15:00:00Z","2026-12-27T15:00:01Z","2026-12-27T15:00:02Z"),
           ("2028-01-03T15:00:00Z","2028-01-03T15:00:01Z","2028-01-03T15:00:02Z"),
        ]
        for obs,rec,now in scenarios:
            with self.subTest(obs=obs),self.assertRaises(ValueError):
                run(row={**QUOTE,"t":obs},receipt={"received_at":rec},now=now)

    def test_quote_venue_flags_sizes_crossed(self):
        for change in [
           {"ax":"Q"},{"bx":"N"},{"ax":" "},{"c":["Y"]},{"c":[]},{"bp":0},{"ap":0},{"bs":0},{"as":False},
           {"bp":13},{"bp":"12.49"},{"bp":-1},{"extra":1},
        ]:
            with self.subTest(change=change),self.assertRaises(ValueError):run(row={**QUOTE,**change})

    def test_trade_venue_corrections_conditions_size(self):
        for change in [
           {"x":"Q"},{"x":"?"},{"c":["@","T"]},{"c":["I"]},{"c":[]},{"p":0},{"s":0},{"s":1.5},{"i":False},
           {"correction":"canceled"},{"trf":"Q"},
        ]:
            with self.subTest(change=change),self.assertRaises(ValueError):run(kind="trade",row={**TRADE,**change})

    def test_bad_json_and_bounded_raw(self):
        for raw in [b"",b"{}",b"[]" ,b"\xff",b" "*(256*1024+1),b'{"quotes":{"DEMO":{"bp":NaN}}}']:
            with self.subTest(size=len(raw)),self.assertRaises(ValueError):run(raw=raw)

    def test_no_mutation_and_no_credentials_in_result(self):
        raw,args=fixture()
        before=copy.deepcopy(args)
        r=preview(raw,**args)
        self.assertEqual(args,before)
        self.assertNotIn("api_key",r);self.assertNotIn("secret",r)
        self.assertNotIn("identity_raw",r);self.assertEqual(r["raw_sha256"],digest(raw))

if __name__=="__main__":unittest.main()
