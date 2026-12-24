import copy
import hashlib
import json
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import threading
from collectors import publish_feed as p
import test_publish_feed as fixture
from test_publish_feed import save

def release(ts, day, total=4000, eligible=4000, changes=None):
    quotes={}
    for i in range(total):
        sym=f"DEMO{i}"
        d=(changes or {}).get(i,day)
        quotes[sym]={"t":sym,"price":10+i,"source_at_kind":"bar_date" if d else "unknown",
            "source_at":d,"bar_date":d,"received_at":ts,"kind":"current" if d==day else "close",
            "src":"Yahoo Finance (batch, delayed)" if d else "Nasdaq screener (last close, not intraday)",
            "url":f"https://finance.yahoo.com/quote/{sym}","session":"regular","ts":ts}
    diag={"eligible":eligible,"min_coverage":max(3000,(eligible*8+9)//10)}
    latest={"v":2,"generated_at":ts,"started_at":ts,"session":"regular",
        "status":"ok","n_quotes":total,"quotes":quotes,"diagnostics":diag,
        "release":{"id":ts,"digest":digest(quotes)},"missing":[],"errors":[]}
    status={"generated_at":ts,"v":1,"collect_ok":True,"publish_ok":True,"status":"ok","n_quotes":total,"diagnostics":diag,"errors":[]}
    return latest,status

def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(",",":")).encode()).hexdigest()

class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.f=fixture.PublisherTest("test_success_and_duplicate_idempotence");self.f.setUp()
        self.old,self.st=release("2026-12-22T16:00:00Z","2026-12-22")
        self.assertEqual(self.pub(self.old,self.st),0)
    def tearDown(self):self.f.tearDown()
    def inputs(self,l,s):
        return {"latest.json":save(self.f.inp/"latest.json",l),"status.json":save(self.f.inp/"status.json",s)}
    def pub(self,l,s):return self.f.pub(self.inputs(l,s))
    def next(self,changes=None,total=4000):
        return release("2026-12-23T16:00:00Z","2026-12-23",total=total,changes=changes)
    def test_exact_retention_idempotent_recovery(self):
        latest,stat=self.next({0:"2026-12-21",1:None})
        f=self.inputs(latest,stat); original={k:v.read_bytes() for k,v in f.items()}
        snap=self.f.root/"snapshot";snap.mkdir()
        self.assertEqual(p.publish(f,str(self.f.repo),wait=lambda _:None,snapshot_dir=snap),0)
        out=self.f.get("latest.json"); status=self.f.get("status.json")
        for sym,reason in [("DEMO0","source_day_regression"),("DEMO1","source_day_unknown")]:
            self.assertEqual(out["quotes"][sym], dict(self.old["quotes"][sym],kind="retained", retained_kind="current", retained=True,retained_reason=reason))
        self.assertEqual(out["release"]["digest"],digest(out["quotes"]))
        self.assertEqual(out["n_quotes"],4000);self.assertEqual(out["n_current"],3998)
        self.assertEqual(out["diagnostics"]["current_bar_count"],3998)
        self.assertEqual(out["diagnostics"]["genuine_quote_count"],3998)
        self.assertEqual(out["diagnostics"]["retained_count"],2)
        self.assertEqual(out["status"],status["status"]);self.assertEqual(status["status"],"degraded")
        self.assertEqual(status["diagnostics"],out["diagnostics"])
        self.assertEqual(json.loads((snap/"latest.json").read_text()),out)
        self.assertEqual(original,{k:v.read_bytes() for k,v in f.items()})
        rev=self.f.rev();self.assertEqual(self.f.pub(f),0);self.assertEqual(self.f.rev(),rev)
        self.assertEqual(self.f.get("map.json")["synthetic"],1)
        self.assertEqual(self.f.get("market_hist.json")["dates"],["2026-12-21"])
        latest,stat=release("2026-12-23T17:00:00Z","2026-12-23")
        self.assertEqual(self.pub(latest,stat),0)
        self.assertNotIn("retained",self.f.get("latest.json")["quotes"]["DEMO0"])
    def test_coverage_and_regular_current_reject(self):
        # 3199 genuine rows below 80% of eligible 4000.
        rev=self.f.rev(); a,b=self.next({i:None for i in range(801)})
        self.assertEqual(self.pub(a,b),2);self.assertEqual(self.f.rev(),rev)
        # 3200 genuine but only 2999 correct current bars.
        a,b=self.next({**{i:None for i in range(800)},**{i:"2026-12-22" for i in range(800,1001)}})
        self.assertEqual(self.pub(a,b),2);self.assertEqual(self.f.rev(),rev)
        # A same-day row marked close cannot satisfy actual current coverage.
        a,b=self.next({**{i:None for i in range(800)},**{i:"2026-12-22" for i in range(800,1000)}})
        a["quotes"]["DEMO1000"]["kind"]="close"
        a["release"]["digest"]=digest(a["quotes"])
        self.assertEqual(self.pub(a,b),2);self.assertEqual(self.f.rev(),rev)
    def test_cas_map_race_preserves_source_input(self):
        a,b=self.next({0:None});f=self.inputs(a,b)
        m={"map.json":save(self.f.inp/"map.json",{"generated_at":a["generated_at"],"synthetic":2})}
        real=p.git;barrier=threading.Barrier(2);local=threading.local()
        def race(args,cwd=None):
            if args[0]=="push" and not getattr(local,"entered",False):
                local.entered=True;barrier.wait(timeout=10)
            return real(args,cwd)
        with patch.object(p,"git",side_effect=race),ThreadPoolExecutor(2) as ex:
            x=ex.submit(self.f.pub,f);y=ex.submit(self.f.pub,m)
            self.assertEqual(x.result(),0);self.assertEqual(y.result(),0)
        self.assertEqual(self.f.get("map.json")["synthetic"],2)
        self.assertEqual(self.f.get("latest.json")["quotes"]["DEMO0"]["received_at"],self.old["generated_at"])
        self.assertEqual(json.loads(f["latest.json"].read_text()),a)
    def test_lease_retry_rederives_from_new_prior(self):
        # A competitor publishes a newer genuine row after our first lease.
        # Retry must use that row, never the first lease's retained payload.
        a,b=release("2026-12-24T16:00:00Z","2026-12-24",changes={0:None})
        inputs=self.inputs(a,b)
        x,y=release("2026-12-23T16:00:00Z","2026-12-23")
        competitive=self.f.root/"competitive"
        competing={"latest.json":save(competitive/"latest.json",x),"status.json":save(competitive/"status.json",y)}
        real=p.git; first=True
        def race(args,cwd=None):
            nonlocal first
            if args[0]=="push" and first:
                first=False
                self.assertEqual(self.f.pub(competing),0)
            return real(args,cwd)
        with patch.object(p,"git",side_effect=race):
            self.assertEqual(self.f.pub(inputs),0)
        row=self.f.get("latest.json")["quotes"]["DEMO0"]
        self.assertEqual(row,dict(x["quotes"]["DEMO0"],kind="retained", retained_kind="current", retained=True,retained_reason="source_day_unknown"))
        self.assertEqual(json.loads(inputs["latest.json"].read_text()),a)
    def test_repeat_retention_keeps_original_kind_and_clock(self):
        a,b=self.next({0:None})
        self.assertEqual(self.pub(a,b),0)
        a,b=release("2026-12-24T16:00:00Z","2026-12-24",changes={0:"2026-12-21"})
        self.assertEqual(self.pub(a,b),0)
        retained=self.f.get("latest.json")["quotes"]["DEMO0"]
        self.assertEqual(retained,dict(self.old["quotes"]["DEMO0"],kind="retained",
            retained_kind="current",retained=True,retained_reason="source_day_regression"))
        a,b=release("2026-12-24T16:30:00Z","2026-12-24")
        self.assertEqual(self.pub(a,b),0)
        self.assertEqual(self.f.get("latest.json")["quotes"]["DEMO0"],a["quotes"]["DEMO0"])
    def test_malformed_prior_and_marker_injection_reject(self):
        a,b=self.next();a["quotes"]["DEMO0"]["retained"]=True
        a["release"]["digest"]=digest(a["quotes"])
        self.assertEqual(self.pub(a,b),2)
        a,b=self.next({0:None})
        bad=copy.deepcopy(self.old);bad["quotes"]["DEMO0"].pop("received_at")
        with self.assertRaises(p.Rejected):p.retention_payload(a,b,bad)

if __name__=="__main__": unittest.main()
