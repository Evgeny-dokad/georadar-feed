"""DATA-16 targeted regression: synthetic public-shaped rows and local bare Git only."""
import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import threading

from collectors import publish_feed as p
from test_publish_feed import save, hist, git
import test_publish_feed as fixture

N = 5579
T1 = "2026-12-24T18:10:00Z"
T2 = "2026-12-24T18:25:00Z"
T3 = "2026-12-24T18:40:00Z"
T4 = "2026-12-24T18:55:00Z"
S = "SYNTH00000"
BADS = [f"SYNTH{i:05}" for i in range(19)]


def row(symbol, t, day="2026-12-24", *, identity=True):
    r = {"t": symbol, "price": 10, "source_at": day, "bar_date": day,
         "source_at_kind": "bar_date", "kind": "current" if day == "2026-12-24" else "close",
         "received_at": t, "session": "post", "src": "Yahoo Finance (batch, delayed)",
         "url": f"https://finance.yahoo.com/quote/{symbol}"}
    if identity:
        r.update(currency="USD", mic="XNAS", exchange="NASDAQ",
            source_identity={"kind": "yahoo_chart_listing", "symbol":symbol, "currency":"USD",
                             "exchangeName":"NMS","fullExchangeName":"NasdaqGS",
                             "exchangeTimezoneName":"America/New_York","instrumentType":"EQUITY"},
            identity={"ticker": symbol,"currency":"USD","mic":"XNAS","src":r["src"],"url":r["url"],
                      "as_of":day,"verified":True})
    return r


def release(t, *, older=(), absent=(), identity=True):
    q = {f"SYNTH{i:05}": row(f"SYNTH{i:05}", t, identity=identity) for i in range(N)}
    for sym in older:
        q[sym] = row(sym, t, "2026-12-23", identity=identity)
    for sym in absent:
        q.pop(sym)
    d = {"eligible":N,"min_coverage":max(3000,(N*8+9)//10), "current_bar_count":len(q)-len(older)}
    out = {"v":2,"generated_at":t,"started_at":(datetime.fromisoformat(t.replace("Z","+00:00"))-timedelta(minutes=1)).isoformat(),
           "session":"post","n_quotes":len(q),"n_current":len(q)-len(older),"quotes":q,
           "status":"degraded" if absent else "ok","diagnostics":d,"errors":[],"missing":list(absent),
           "release":{"id":t,"digest":p._digest(q)}}
    stat = {"v":1,"generated_at":t,"n_quotes":len(q),"status":out["status"],"collect_ok":True,
            "publish_ok":True,"diagnostics":d,"errors":[]}
    return out,stat


class QuarantineTest(unittest.TestCase):
    # Reuse fixture helper, not inherited tests.
    setUp=fixture.PublisherTest.setUp
    tearDown=fixture.PublisherTest.tearDown
    get=fixture.PublisherTest.get
    rev=fixture.PublisherTest.rev
    pub=fixture.PublisherTest.pub

    def send(self, rel, *, snapshot=None):
        out,stat=rel
        out["release"]["digest"]=p._digest(out["quotes"])
        f={"latest.json":save(self.inp/"latest.json",out),"status.json":save(self.inp/"status.json",stat)}
        return p.publish(f,str(self.repo),wait=lambda _:None,snapshot_dir=snapshot)

    def seed_good(self):
        # Actual old producer lacks listing identity; its source day/receipt
        # remain worthy of a quarantine floor, not a verified current listing.
        self.assertEqual(self.send(release(T1,identity=False)),0)

    def check(self, count):
        latest=self.get("latest.json"); status=self.get("status.json"); archive=self.get(p.QUARANTINE)
        self.assertEqual(len(latest["quotes"]),count)
        self.assertEqual(latest["n_quotes"],count)
        self.assertEqual(status["n_quotes"],count)
        self.assertEqual(latest["release"]["digest"],p._digest(latest["quotes"]))
        self.assertEqual(latest["release"]["quarantine_digest"],p._digest(archive["records"]))
        self.assertEqual(status["quarantine_digest"],archive["digest"])
        self.assertEqual(archive["generated_at"],latest["generated_at"])
        self.assertEqual(status["generated_at"],latest["generated_at"])
        self.assertEqual(latest["diagnostics"]["genuine_quote_count"],count)
        self.assertFalse(latest["quotes"].keys() & archive["records"].keys())
        self.assertEqual(self.get("map.json")["synthetic"],1)
        self.assertEqual(self.get("market_hist.json"),hist(["2026-12-21"]))
        return latest,status,archive

    def test_19_regressions_and_repeated_release_recovery(self):
        self.seed_good()
        snap=self.root/"snap";snap.mkdir()
        rel=release(T2,older=BADS)
        self.assertEqual(self.send(rel,snapshot=snap),0)
        latest,status,archive=self.check(N-19)
        self.assertEqual(set(BADS),set(archive["records"]))
        self.assertEqual(set(BADS),set(latest["missing"]))
        self.assertEqual(latest["n_current"],N-19)
        self.assertEqual(status["status"],"degraded")
        self.assertEqual(status["diagnostics"]["known_day_regressions"],19)
        self.assertEqual(archive["records"][S],row(S,T1,identity=False))
        self.assertEqual(set(x.name for x in snap.iterdir()),{"latest.json","status.json"})
        self.assertEqual(json.loads((snap/"latest.json").read_text()),latest)
        # Replaying exact collection is idempotent.
        rev=self.rev();self.assertEqual(self.send(rel),0);self.assertEqual(self.rev(),rev)
        # A second older collection cannot bypass the floor.
        self.assertEqual(self.send(release(T3,older=BADS)),0)
        _,_,archive=self.check(N-19)
        self.assertEqual(archive["records"][S],row(S,T1,identity=False))
        # Corrected provider dates with chart identity recover.
        self.assertEqual(self.send(release(T4)),0)
        latest,status,archive=self.check(N)
        self.assertEqual(archive["records"],{})
        self.assertEqual(latest["quotes"][S],row(S,T4))
        self.assertEqual(status["status"],"ok")

    def test_missing_and_unknown_date_or_identity_cannot_reset_floor(self):
        self.seed_good()
        self.assertEqual(self.send(release(T2,absent=[S])),0)
        self.check(N-1)
        r=release(T3)
        r[0]["quotes"][S]={"t":S,"price":9,"received_at":T3,"source_at":None,"source_at_kind":"unknown","kind":"close",
                            "src":"Nasdaq screener (last close, not intraday)"}
        self.assertEqual(self.send(r),0)
        self.check(N-1)
        r=release(T4);r[0]["quotes"][S]=row(S,T4,identity=False)
        self.assertEqual(self.send(r),0)
        self.check(N-1)
        self.assertEqual(self.get(p.QUARANTINE)["records"][S],row(S,T1,identity=False))

    def test_recovery_requires_listing_identity_not_just_fresh_receipt(self):
        self.seed_good();self.assertEqual(self.send(release(T2,older=[S])),0)
        self.check(N-1)
        r=release(T3)
        r[0]["quotes"][S]["source_identity"]["symbol"]="OTHER_SYNTH"
        self.assertEqual(self.send(r),0)
        self.check(N-1)
        r=release(T4)
        r[0]["quotes"][S]=row(S,T4,"2026-12-28")
        self.assertEqual(self.send(r),0)
        self.check(N-1)

    def test_coverage_floor_and_history_preserved(self):
        self.seed_good();rev=self.rev()
        r=release(T2,older=[f"SYNTH{i:05}" for i in range(1400)])
        self.assertEqual(self.send(r),2);self.assertEqual(self.rev(),rev)
        self.assertEqual(self.get("market_hist.json"),hist(["2026-12-21"]))
        # The same strict guard refuses any history mutation in a derived release.
        r=release(T3,older=BADS)
        f={"latest.json":save(self.inp/"latest.json",r[0]),"status.json":save(self.inp/"status.json",r[1]),
           "market_hist.json":save(self.inp/"market_hist.json",hist(["2026-12-22"]))}
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)

    def test_tampered_or_lost_archive_fails_closed(self):
        self.seed_good();self.assertEqual(self.send(release(T2,older=[S])),0)
        clone=self.root/"attack"
        git(["clone","-b","feed",str(self.repo),str(clone)])
        git(["config","user.name","synthetic"],clone);git(["config","user.email","synthetic@example.invalid"],clone)
        obj=json.loads((clone/p.QUARANTINE).read_text());obj["records"][S]["source_at"]="2026-12-23"
        save(clone/p.QUARANTINE,obj);git(["add","."],clone);git(["commit","-m","synthetic corrupt archive"],clone)
        git(["push",str(self.repo),"feed"],clone)
        rev=self.rev();self.assertEqual(self.send(release(T3)),2);self.assertEqual(self.rev(),rev)
        (clone/p.QUARANTINE).unlink();git(["add","-A"],clone);git(["commit","-m","synthetic missing archive"],clone)
        git(["push",str(self.repo),"feed"],clone)
        rev=self.rev();self.assertEqual(self.send(release(T4)),2);self.assertEqual(self.rev(),rev)

    def test_reject_caller_archive_or_retained_marker(self):
        self.seed_good();rev=self.rev()
        r=release(T2);r[0]["quotes"][S]["kind"]="retained"
        self.assertEqual(self.send(r),2);self.assertEqual(self.rev(),rev)
        f={p.QUARANTINE:save(self.inp/p.QUARANTINE,{"v":1,"records":{}})}
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)

    def test_map_cas_race_rederives_and_preserves_sidecar(self):
        self.seed_good();rel=release(T2,older=BADS)
        m={"map.json":save(self.inp/"map.json",{"generated_at":T2,"synthetic":2})}
        real=p.git;barrier=threading.Barrier(2);local=threading.local()
        def race(args,cwd=None):
            if args[0]=="push" and not getattr(local,"entered",False):
                local.entered=True;barrier.wait(timeout=20)
            return real(args,cwd)
        with patch.object(p,"git",side_effect=race),ThreadPoolExecutor(2) as ex:
            a=ex.submit(self.send,rel);b=ex.submit(self.pub,m)
            self.assertEqual(a.result(),0);self.assertEqual(b.result(),0)
        self.assertEqual(self.get("map.json")["synthetic"],2)
        self.assertEqual(len(self.get(p.QUARANTINE)["records"]),19)
        self.assertEqual(len(self.get("latest.json")["quotes"]),N-19)


if __name__=="__main__": unittest.main()
