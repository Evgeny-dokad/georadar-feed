import json
import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import threading
from collectors import publish_feed as p

T1="2026-12-22T14:00:00Z"
T2="2026-12-22T14:15:00Z"

def payload(t, price=10):
    quotes={str(i):{"price":price} for i in range(3000)}
    return {"v":2,"generated_at":t,"n_quotes":3000,"status":"ok","quotes":quotes,"release":{"id":t,"digest":hashlib.sha256(json.dumps(quotes,sort_keys=True,separators=(",",":")).encode()).hexdigest()}}
def status(t, ok=True):
    return {"v":1,"generated_at":t,"collect_ok":ok,"status":"ok" if ok else "collect-failed","publish_ok":True,"n_quotes":3000 if ok else 0}
def hist(days):
    return {"dates":days,"v":{"DEMO":[100]*len(days)},"c":{"DEMO":[10]*len(days)}}
def save(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,separators=(",",":")),encoding="utf8")
    return path
def git(args, cwd=None):
    return subprocess.check_output(["git",*args],cwd=cwd,stderr=subprocess.DEVNULL,text=True).strip()

class PublisherTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.repo=self.root/"bare.git";self.seed=self.root/"seed"
        git(["init","--bare",str(self.repo)])
        git(["init","-b","feed",str(self.seed)])
        git(["config","user.name","fixture"],self.seed);git(["config","user.email","fixture@example.invalid"],self.seed)
        for name,v in {"latest.json":payload(T1),"status.json":status(T1),"market_hist.json":hist(["2026-12-21"]),"map.json":{"generated_at":T1,"synthetic":1}}.items():save(self.seed/name,v)
        save(self.seed/"neighbor.json",{"keep":True})
        git(["add","."],self.seed);git(["commit","-m","fixture"],self.seed);git(["push",str(self.repo),"feed"],self.seed)
        self.inp=self.root/"input";self.inp.mkdir()
    def tearDown(self):self.tmp.cleanup()
    def get(self,n):return json.loads(git(["--git-dir",str(self.repo),"show","feed:"+n]))
    def rev(self):return git(["--git-dir",str(self.repo),"rev-parse","feed"])
    def release(self,t=T2):return {"latest.json":save(self.inp/"latest.json",payload(t)),"status.json":save(self.inp/"status.json",status(t))}
    def pub(self,f):return p.publish(f,str(self.repo),wait=lambda _:None)
    def test_success_and_duplicate_idempotence(self):
        f=self.release();self.assertEqual(self.pub(f),0);rev=self.rev()
        self.assertEqual(self.pub(f),0);self.assertEqual(self.rev(),rev)
        self.assertEqual(self.get("latest.json")["generated_at"],T2)
        self.assertEqual(self.get("map.json")["synthetic"],1);self.assertTrue(self.get("neighbor.json")["keep"])
        self.assertEqual(self.get("market_hist.json"),hist(["2026-12-21"]))
    def test_reject_bad_json_and_missing_coverage(self):
        rev=self.rev();f=self.release();f["latest.json"].write_text("bad")
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
        f["latest.json"].write_text(json.dumps({"v":2,"generated_at":T2,"n_quotes":1,"quotes":{"A":{"price":10}}}))
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
    def test_concurrent_map_and_quotes(self):
        f=self.release();m={"map.json":save(self.inp/"map.json",{"generated_at":T2,"synthetic":2})}
        real=p.git;barrier=threading.Barrier(2);local=threading.local()
        def race(args,cwd=None):
            if args[0]=="push" and not getattr(local,"entered",False):
                local.entered=True;barrier.wait(timeout=10)
            return real(args,cwd)
        with patch.object(p,"git",side_effect=race),ThreadPoolExecutor(2) as ex:
            x=ex.submit(self.pub,f);y=ex.submit(self.pub,m)
            self.assertEqual(x.result(),0);self.assertEqual(y.result(),0)
        self.assertEqual(self.get("latest.json")["generated_at"],T2)
        self.assertEqual(self.get("map.json")["synthetic"],2);self.assertTrue(self.get("neighbor.json")["keep"])
        self.assertEqual(self.get("market_hist.json"),hist(["2026-12-21"]))
    def test_old_quote_transaction_does_not_overwrite_newer_status_or_hist(self):
        f=self.release();self.assertEqual(self.pub(f),0);rev=self.rev()
        f=self.release(T1)
        f["market_hist.json"]=save(self.inp/"market_hist.json",hist(["2026-12-20"]))
        self.assertEqual(self.pub(f),0);self.assertEqual(self.rev(),rev)
    def test_later_receipt_cannot_regress_known_source_day(self):
        def release(t, source):
            latest=payload(t)
            if source is None:
                latest["quotes"]["0"].update(source_at_kind="unknown",source_at=None)
            else:
                latest["quotes"]["0"].update(source_at_kind="bar_date",source_at=source,bar_date=source)
            latest["release"]["digest"]=hashlib.sha256(json.dumps(latest["quotes"],sort_keys=True,separators=(",",":")).encode()).hexdigest()
            return {"latest.json":save(self.inp/"latest.json",latest),"status.json":save(self.inp/"status.json",status(t))}
        t1="2026-12-22T21:26:30Z";t2="2026-12-23T01:01:40Z"
        self.assertEqual(self.pub(release(t1,"2026-12-22")),0)
        rev=self.rev()
        self.assertEqual(self.pub(release(t2,"2026-12-21")),2);self.assertEqual(self.rev(),rev)
        self.assertEqual(self.pub(release(t2,None)),2);self.assertEqual(self.rev(),rev)
        self.assertEqual(self.get("latest.json")["generated_at"],t1)
        self.assertEqual(self.pub(release(t2,"2026-12-22")),0)
        t3="2026-12-23T16:00:00Z"
        self.assertEqual(self.pub(release(t3,"2026-12-23")),0)
        self.assertEqual(self.get("latest.json")["quotes"]["0"]["source_at"],"2026-12-23")

    def test_calendar_session_release_and_diagnostic(self):
        x=payload("2026-12-24T18:06:00Z")
        x.update(started_at="2026-12-24T18:05:00Z",session="regular")
        snap=self.root/"calendar-snap";snap.mkdir()
        rev=self.rev()
        f={"latest.json":save(self.inp/"latest.json",x),
           "status.json":save(self.inp/"status.json",status(x["generated_at"]))}
        self.assertEqual(p.publish(f,str(self.repo),wait=lambda _:None,snapshot_dir=snap),2)
        self.assertEqual(self.rev(),rev)
        self.assertEqual(p.diagnostic.read_failure(snap),{"category":"calendar_session_mismatch"})
        x["session"]="post";save(f["latest.json"],x)
        self.assertEqual(self.pub(f),0)
        self.assertEqual(self.get("market_hist.json"),hist(["2026-12-21"]))
        self.assertEqual(self.get("map.json")["synthetic"],1)
        x.update(generated_at="2026-12-25T15:01:00Z",started_at="2026-12-25T15:00:00Z",session="regular")
        with self.assertRaises(p.Rejected):p.validate_quotes(x)
        x.update(generated_at="2028-01-03T15:01:00Z",started_at="2028-01-03T15:00:00Z",session="regular")
        with self.assertRaisesRegex(p.Rejected,"market calendar coverage not verified"):p.validate_quotes(x)

    def test_status_failure_preserves_last_quote(self):
        f={"status.json":save(self.inp/"status.json",status(T2,False))}
        self.assertEqual(self.pub(f),0)
        self.assertEqual(self.get("latest.json")["generated_at"],T1)
        self.assertFalse(self.get("status.json")["collect_ok"])
    def test_publish_failure_marker_does_not_replace_quote(self):
        x=status(T2);x["publish_ok"]=False;x["status"]="publish-failed"
        self.assertEqual(self.pub({"status.json":save(self.inp/"status.json",x)}),0)
        self.assertEqual(self.get("latest.json")["generated_at"],T1)
    def test_clone_failure_no_push(self):
        rev=self.rev()
        real=p.git
        def fail(args,cwd=None):
            if args[0]=="clone":raise OSError("synthetic read failure")
            self.fail("must not call any later command")
        with patch.object(p,"git",side_effect=fail):
            self.assertEqual(self.pub(self.release()),1)
        self.assertEqual(self.rev(),rev)
    def test_history_guard_rejects_any_legacy_or_verified_change(self):
        rev=self.rev();f=self.release()
        f["market_hist.json"]=save(self.inp/"market_hist.json",hist(["2026-12-22"]))
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
        h=hist(["2026-12-21","2026-12-22"])
        save(f["market_hist.json"],h)
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
        # Explicit rollback: future data remains intact even on an attempted downgrade.
        future=hist(["2026-12-21"])
        future["verified"]={"source_at_kind":"bar_date","legacy_unverified":True,"dates":["2026-12-22"],"v":{"X":[100]},"c":{"X":[10]}}
        with self.assertRaises(p.Rejected):
            p.validate_history(hist(["2026-12-21"]),future)
        p.validate_history(future,future)

    def test_map_stale_cannot_regress(self):
        m={"map.json":save(self.inp/"map.json",{"generated_at":T2,"synthetic":2})}
        self.assertEqual(self.pub(m),0);rev=self.rev()
        m={"map.json":save(self.inp/"map.json",{"generated_at":T1,"synthetic":1})}
        self.assertEqual(self.pub(m),0);self.assertEqual(self.rev(),rev)
    def test_exact_published_snapshot(self):
        snap=self.root/"snap";snap.mkdir()
        self.assertEqual(p.publish(self.release(),str(self.repo),wait=lambda _:None,snapshot_dir=snap),0)
        self.assertEqual(json.loads((snap/"latest.json").read_text()),self.get("latest.json"))
        self.assertEqual(json.loads((snap/"status.json").read_text()),self.get("status.json"))
    def test_status_count_mismatch(self):
        rev=self.rev();f=self.release()
        bad=status(T2);bad["n_quotes"]=9999;save(f["status.json"],bad)
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
    def test_success_status_cannot_desync(self):
        rev=self.rev()
        self.assertEqual(self.pub({"status.json":save(self.inp/"status.json",status(T2))}),2)
        self.assertEqual(self.rev(),rev)
if __name__=="__main__": unittest.main()
