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
    def test_legacy_history_cannot_be_modified(self):
        rev=self.rev();f=self.release()
        f["market_hist.json"]=save(self.inp/"market_hist.json",hist(["2026-12-22"]))
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
        f["market_hist.json"]=save(self.inp/"market_hist.json",hist(["2026-12-21","2026-12-22"]))
        self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)

    def test_verified_history_publication_and_rollback_guard(self):
        post="2026-12-22T21:40:00Z"
        latest=payload(post)
        latest["session"]="post"
        latest["quotes"]={f"X{i}":{"t":f"X{i}","price":10,"volume":100,"source_at_kind":"bar_date","source_at":"2026-12-22","bar_date":"2026-12-22","kind":"current","src":"Yahoo Finance (batch, delayed)","url":f"https://finance.yahoo.com/quote/X{i}"} for i in range(3000)}
        latest["release"]["digest"]=hashlib.sha256(json.dumps(latest["quotes"],sort_keys=True,separators=(",",":")).encode()).hexdigest()
        legacy=hist(["2026-12-21"]);h=json.loads(json.dumps(legacy))
        self.assertTrue(p.append_verified_day(h,"2026-12-22",latest["quotes"],3000))
        with self.assertRaises(p.Rejected):p.validate_history(h,None)
        f={"latest.json":save(self.inp/"latest.json",latest),"status.json":save(self.inp/"status.json",status(post)),
           "market_hist.json":save(self.inp/"market_hist.json",h)}
        invalid=json.loads(json.dumps(h));invalid["verified"]["c"]["X0"][0]=9
        save(f["market_hist.json"],invalid);rev=self.rev();self.assertEqual(self.pub(f),2);self.assertEqual(self.rev(),rev)
        save(f["market_hist.json"],h);self.assertEqual(self.pub(f),0)
        self.assertEqual(self.get("market_hist.json"),h);self.assertEqual(self.get("map.json")["synthetic"],1)
        # A rollback to guard emits latest/status only, not history.
        f2=self.release("2026-12-22T21:55:00Z");self.assertEqual(self.pub(f2),0)
        self.assertEqual(self.get("market_hist.json"),h)
        # A malicious writer attempting downgrade or altered legacy cannot overwrite.
        rev=self.rev();f2["market_hist.json"]=save(self.inp/"market_hist.json",legacy)
        self.assertEqual(self.pub(f2),2);self.assertEqual(self.rev(),rev)

    def test_calendar_cutoff_publisher_and_release_session(self):
        def release(day,stamp):
            q={"t":"A","price":10,"volume":100,"source_at_kind":"bar_date","source_at":day,"bar_date":day,
               "kind":"current","src":"Yahoo Finance (batch, delayed)","url":"https://finance.yahoo.com/quote/A"}
            h=hist(["2026-12-21"]);self.assertTrue(p.append_verified_day(h,day,{"A":q}))
            latest={"generated_at":stamp,"session":"post","quotes":{"A":q}}
            return h,latest
        h,l=release("2026-12-24","2026-12-24T18:19:59Z")
        with self.assertRaises(p.Rejected):p.validate_verified_release(h,None,l,1)
        l["generated_at"]="2026-12-24T18:20:00Z"
        p.validate_verified_release(h,None,l,1)
        h,l=release("2026-12-25","2026-12-25T21:40:00Z")
        with self.assertRaises(p.Rejected):p.validate_verified_release(h,None,l,1)
        x=payload("2026-12-24T18:06:00Z");x.update(started_at="2026-12-24T18:05:00Z",session="regular")
        with self.assertRaises(p.Rejected):p.validate_quotes(x)
        x["session"]="post";p.validate_quotes(x)
        x.update(generated_at="2026-12-25T15:01:00Z",started_at="2026-12-25T15:00:00Z",session="regular")
        with self.assertRaises(p.Rejected):p.validate_quotes(x)

    def test_verified_alignment_missing_and_new_symbols(self):
        def q(t,d):
            return {"t":t,"price":10,"volume":100,"source_at_kind":"bar_date","source_at":d,"bar_date":d,"kind":"current","src":"Yahoo Finance (batch, delayed)","url":f"https://finance.yahoo.com/quote/{t}"}
        h=hist(["2026-12-21"]); day1="2026-12-22";day2="2026-12-23"
        self.assertTrue(p.append_verified_day(h,day1,{"A":q("A",day1),"B":q("B",day1)}))
        old=json.loads(json.dumps(h))
        self.assertTrue(p.append_verified_day(h,day2,{"B":q("B",day2),"C":q("C",day2),"OLD":q("OLD",day1)}))
        self.assertEqual(h["verified"]["v"]["A"],[100,None])
        self.assertEqual(h["verified"]["c"]["C"],[None,10])
        self.assertNotIn("OLD",h["verified"]["c"])
        p.validate_history(h,old)
        self.assertFalse(p.append_verified_day(h,day2,{"A":q("A",day2)}))
        bad=json.loads(json.dumps(h));bad["verified"]["c"]["C"][0]=1
        with self.assertRaises(p.Rejected):p.validate_history(bad,old)
        bad=json.loads(json.dumps(h));bad["verified"]["c"]["A"]=[10]
        with self.assertRaises(p.Rejected):p.validate_history(bad,old)
        bad=json.loads(json.dumps(h));bad["v"]["DEMO"][0]=9
        with self.assertRaises(p.Rejected):p.validate_history(bad,old)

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
