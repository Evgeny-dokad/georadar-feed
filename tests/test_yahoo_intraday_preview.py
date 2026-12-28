"""DATA-01 synthetic minute preview tests; no provider calls or files."""
import contextlib, io, json, unittest, sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from test_quote_producer import q
with patch.dict(sys.modules, {"quotes_feed": q}):
    import yahoo_intraday_preview as p

UTC=timezone.utc
REG=datetime(2026,12,22,15,3,tzinfo=UTC)
def bar(at, *vals):
    return (at,*(vals or (10,11,9,10.5,100)))
def metadata(**edits):
    return dict(symbol="DEMO", currency="USD", exchangeName="NMS", fullExchangeName="NasdaqGS",
                exchangeTimezoneName="America/New_York", instrumentType="EQUITY", dataGranularity="1m") | edits
class Bars:
    def __init__(self, rows, columns=p.COLS): self.rows=rows;self.columns=list(columns)
    def __len__(self): return len(self.rows)
    def __getitem__(self, key): return self
    def itertuples(self,index=True,name=None): return iter(self.rows)

class IntradayPreview(unittest.TestCase):
    def norm(self, rows=None, md=None, at=REG, symbol="DEMO"):
        return p.normalize(symbol,Bars(rows if rows is not None else [bar(at-timedelta(minutes=1))]),md if md is not None else metadata(),at)
    def test_timestamp_interval_not_a_trade_and_receipt_distinct(self):
        r=self.norm();self.assertEqual(r["state"],"ready");o=r["observation"]
        self.assertEqual(o["source_at"],"2026-12-22T15:02:00Z")
        self.assertEqual(o["source_at_kind"],"interval_start")
        self.assertEqual(o["bar_end_exclusive"],"2026-12-22T15:03:00Z")
        self.assertEqual(r["received_at"],"2026-12-22T15:03:00Z")
        self.assertIsNone(o["last_trade_at"]);self.assertFalse(r["live"])
        self.assertFalse(r["entitlement_verified"]);self.assertFalse(r["coverage_complete"])
        self.assertEqual(r["mic"],"XNAS");self.assertEqual(r["currency"],"USD")
    def test_future_and_open_bar_excluded(self):
        r=self.norm([bar(REG-timedelta(minutes=1)),bar(REG),bar(REG+timedelta(minutes=1))])
        self.assertEqual(r["skipped"]["incomplete-or-future"],2)
        self.assertEqual(r["observation"]["bar_start"],"2026-12-22T15:02:00Z")
    def test_prior_session_or_previous_day_never_fallback(self):
        self.assertEqual(self.norm([bar(REG-timedelta(days=1))])["state"],"unavailable")
        at=datetime(2026,12,22,14,30,tzinfo=UTC)
        self.assertEqual(self.norm([bar(at-timedelta(minutes=1))],at=at)["state"],"unavailable")
    def test_pre_and_post(self):
        for at,expected in [(datetime(2026,12,22,10,tzinfo=UTC),"pre"),(datetime(2026,12,22,21,2,tzinfo=UTC),"post")]:
            self.assertEqual(self.norm(at=at)["observation"]["session"],expected)
    def test_early_close_at_13_and_17_new_york(self):
        at=datetime(2026,12,24,18,1,tzinfo=UTC)
        r=self.norm([bar(at-timedelta(minutes=2)),bar(at-timedelta(minutes=1))],at=at)
        self.assertEqual(r["observation"]["session"],"post");self.assertEqual(r["skipped"]["outside-current-session"],1)
        self.assertEqual(self.norm(at=datetime(2026,12,24,22,tzinfo=UTC))["state"],"closed")
    def test_holiday_and_calendar_expiry(self):
        self.assertEqual(self.norm(at=datetime(2026,12,25,15,tzinfo=UTC))["state"],"closed")
        self.assertEqual(self.norm(at=datetime(2028,1,3,15,tzinfo=UTC))["state"],"invalid")
    def test_dst_session(self):
        at=datetime(2026,7,6,13,31,tzinfo=UTC)
        self.assertEqual(self.norm(at=at)["observation"]["session"],"regular")
    def test_stale_bar_rejected(self):
        self.assertEqual(self.norm([bar(REG-timedelta(minutes=22))])["skipped"]["stale"],1)
        at=REG+timedelta(hours=1)
        self.assertEqual(self.norm([bar(REG)],at=at)["skipped"]["stale"],1)
    def test_metadata_fail_closed(self):
        for edits in [dict(symbol="OTHER"),dict(currency="CAD"),dict(fullExchangeName="NYSE"),dict(instrumentType="ETF"),dict(exchangeTimezoneName="UTC"),dict(dataGranularity="5m"),dict(exchangeName="UNKNOWN")]:
            self.assertEqual(self.norm(md=metadata(**edits))["state"],"invalid")
    def test_other_exact_listing_mapping(self):
        self.assertEqual(self.norm(md=metadata(exchangeName="NYQ",fullExchangeName="NYSE"))["mic"],"XNYS")
    def test_duplicate_timestamp_not_accepted_even_if_one_bad(self):
        at=REG-timedelta(minutes=1)
        for first in [bar(at),bar(at,10,8,9,10,100)]:
            r=self.norm([first,bar(at)])
            self.assertEqual(r["state"],"unavailable");self.assertEqual(r["skipped"]["duplicate"],1)
    def test_bad_ohlcv_zero_volume_and_nonfinite(self):
        a=REG-timedelta(minutes=1)
        for vals in [(10,8,9,10,100),(10,11,9,10,0),(10,11,9,float("nan"),100),("10",11,9,10,100),(10,11,9,10,True),(10,11,9,10,1.5)]:
            self.assertEqual(self.norm([bar(a,*vals)])["skipped"]["malformed"],1)
    def test_naive_or_subminute_timestamps(self):
        a=REG-timedelta(minutes=1)
        for d in [a.replace(tzinfo=None),a.replace(second=1)]:
            self.assertEqual(self.norm([bar(d)])["skipped"]["malformed"],1)
    def test_ambiguous_columns(self):
        r=p.normalize("DEMO",Bars([bar(REG-timedelta(minutes=1))],("Open","Open","Low","Close","Volume")),metadata(),REG)
        self.assertEqual(r["state"],"invalid")
    def test_bad_ticker(self):
        for s in ["^GSPC","DEMO/1","DEMO,ANOTHER","aapl",""]:
            self.assertEqual(self.norm(symbol=s)["state"],"invalid")
    def test_collect_uses_one_cache_path_no_lazy_calls(self):
        calls=[]
        class T:
            def __init__(self,s): self._price_history=None;calls.append(s)
            def history(self,**kw):
                calls.append(kw);self._price_history=SimpleNamespace(_history_metadata=metadata())
                return Bars([bar(REG-timedelta(minutes=1))])
            @property
            def info(self): raise AssertionError("no info call")
            @property
            def history_metadata(self): raise AssertionError("no lazy call")
        clock=iter([REG-timedelta(seconds=5),REG])
        with patch.object(q.yf,"__version__","1.8.0",create=True),patch.object(q.yf,"Ticker",T,create=True):
            r=p.collect("DEMO",clock=lambda:next(clock))
        self.assertEqual(r["state"],"ready")
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[1],dict(period="1d",interval="1m",start=None,end=None,prepost=True,actions=False,auto_adjust=False,back_adjust=False,repair=False,rounding=False,keepna=True,timeout=10,raise_errors=True))
    def test_closed_version_and_provider_failure(self):
        with patch.object(q.yf,"__version__","8.0",create=True),patch.object(q.yf,"Ticker",side_effect=AssertionError,create=True) as t:
            self.assertEqual(p.collect("DEMO",clock=lambda:REG)["state"],"unavailable")
            t.assert_not_called()
        with patch.object(q.yf,"__version__","1.8.0",create=True),patch.object(q.yf,"Ticker",side_effect=OSError,create=True) as t:
            self.assertEqual(p.collect("DEMO",clock=lambda:datetime(2026,12,25,15,tzinfo=UTC))["state"],"closed")
            t.assert_not_called()
            self.assertEqual(p.collect("DEMO",clock=lambda:REG)["reason"],"provider-request-failed")
            t.assert_called_once()
    def test_cli_stdout_only(self):
        with patch.object(p,"collect",return_value=self.norm()),contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(p.main(["DEMO"]),0)
            self.assertFalse(json.loads(out.getvalue())["live"])
if __name__=="__main__": unittest.main()
