import copy
import hashlib
import json
import unittest
from collectors.instrument_registry import SEC_URL
from collectors.instrument_registry_assembly import assemble

NOW="2026-12-28T19:30:00Z"

def quote(t,day,mic="XNAS"):
    url="https://finance.yahoo.com/quote/"+t
    name,full,exchange={"XNAS":("NMS","NasdaqGS","NASDAQ"),"XNYS":("NYQ","NYSE","NYSE")}[mic]
    src="Yahoo Finance (batch, delayed)"
    return {"t":t,"kind":"current","bar_date":day,"source_at":day,"source_at_kind":"bar_date",
            "received_at":day+"T17:00:00Z","mic":mic,"currency":"USD","exchange":exchange,"src":src,"url":url,
            "source_identity":{"kind":"yahoo_chart_listing","symbol":t,"currency":"USD","exchangeName":name,
             "fullExchangeName":full,"exchangeTimezoneName":"America/New_York","instrumentType":"EQUITY"},
            "identity":{"ticker":t,"currency":"USD","mic":mic,"src":src,"url":url,"as_of":day,"verified":True}}

def att(t="ALPHA",cik="0000000001",iid="fixture-registry:security-001",lo="2026-12-23",hi="2026-12-29",obs="2026-12-28",mic="XNAS",tag="alpha"):
    raw=("Synthetic independent documented alias record "+tag).encode()
    return {"ticker":t,"mic":mic,"cik":cik,"type":"equity","instrument_id":iid,
            "id_authority":"fixture-registry","authority_host":"registry.example","source_name":"Synthetic independent registry",
            "source_url":"https://registry.example/records/"+tag,"document_date":"2026-12-28",
            "received_at":"2026-12-28T19:10:00Z","as_of":obs,"valid_from":lo,"valid_to":hi,
            "raw":raw,"sha256":hashlib.sha256(raw).hexdigest(),"verified":True,"attestation_id":"fixture:"+tag}

def proof(t="ALPHA",cik=1,obs="2026-12-28",mic="XNAS",a=None):
    raw=json.dumps({"fields":["cik","name","ticker","exchange"],"data":[[cik,"Synthetic issuer",t,{"XNAS":"Nasdaq","XNYS":"NYSE"}[mic]]]}).encode()
    return {"sec_raw":raw,"sec_url":SEC_URL,"sec_received_at":obs+"T16:00:00Z","quotes":{t:quote(t,obs,mic)},
            "association_cutoff":obs+"T18:00:00Z","attestations":[att(t, str(cik).zfill(10),obs=obs,mic=mic) if a is None else a]}

class RegistryAssembly(unittest.TestCase):
    def check(self,proofs,mode="synthetic"):
        return assemble(proofs,NOW,mode)
    def blocked(self,proofs,code=None,mode="synthetic"):
        r=self.check(proofs,mode)
        self.assertEqual(r["state"],"blocked")
        self.assertEqual(r["registry"],[])
        self.assertFalse(r["write_enabled"])
        if code:self.assertEqual(r["code"],code)
    def test_attested_terminal_shape(self):
        p=proof();r=self.check([p])
        self.assertEqual(r["state"],"synthetic-preview")
        a=r["registry"][0]
        self.assertEqual({k:a[k] for k in ("ticker","exchange","instrument_id","type","cik","valid_from","valid_to","verified")},
                         {"ticker":"ALPHA","exchange":"XNAS","instrument_id":"fixture-registry:security-001","type":"equity",
                          "cik":"0000000001","valid_from":"2026-12-23","valid_to":"2026-12-29","verified":True})
        self.assertTrue(a["_synthetic"])
        self.assertEqual(a["association_sec_sha256"],hashlib.sha256(p["sec_raw"]).hexdigest())
        self.assertEqual(a["source_sha256"],p["attestations"][0]["sha256"])
        self.assertEqual(len(a["association_quote_envelope_sha256"]),64)
        self.assertFalse(r["write_enabled"])
    def test_no_candidate_promotion(self):
        p=proof();p["attestations"]=[]
        self.blocked([p],"stable-alias-evidence-missing")
        r=self.check([p,proof("BRAVO",2,a=att("BRAVO","0000000002","fixture-registry:security-002",tag="bravo"))])
        self.assertEqual(r["candidate_only_unassembled"],1)
        self.assertEqual([x["ticker"] for x in r["registry"]],["BRAVO"])
    def test_replay_raw_association_not_asserted_candidate(self):
        for mutate in (
            lambda p:p.update(sec_url="https://fake.example"),
            lambda p:p.update(sec_received_at="2026-12-27T16:00:00Z"),
            lambda p:p["quotes"]["ALPHA"].update(kind="retained"),
            lambda p:p["quotes"]["ALPHA"]["source_identity"].update(instrumentType="ETF"),
            lambda p:p["quotes"]["ALPHA"]["identity"].update(mic="XNYS"),
            lambda p:p["quotes"]["ALPHA"].update(received_at="2026-12-28T19:31:00Z"),
            lambda p:p.update(association_cutoff="2026-12-28T19:31:00Z"),
        ):
            p=proof();mutate(p);self.blocked([p])
    def test_independent_attestation_and_exact_association(self):
        for k,v in (("ticker","OTHER"),("mic","XNYS"),("cik","0000000002"),("type","etf"),("as_of","2026-12-27"),
                    ("verified",False),("attestation_id",""),("id_authority","other"),
                    ("instrument_id","ticker:ALPHA"),("instrument_id","fixture-registry:ALPHA"),
                    ("instrument_id","fixture-registry:0000000001"),("instrument_id","cik:0000000001")):
            p=proof();p["attestations"][0][k]=v;self.blocked([p])
        p=proof();del p["attestations"][0]["instrument_id"];self.blocked([p],"attestation-shape")
    def test_exact_bytes_and_independent_source(self):
        for k,v in (("raw",b"substituted"),("sha256","0"*64),("source_url","https://registry.example/records/a?key=no"),
                    ("authority_host","www.sec.gov"),("source_url","https://registry.example/../other"),
                    ("source_url","https://registry.example/records/a#other"),("source_url","http://registry.example/records/a"),
                    ("source_url","https://registry.example@evil.example/records/a")):
            p=proof();p["attestations"][0][k]=v;self.blocked([p])
        p=proof();p["attestations"][0].update(authority_host="www.sec.gov",source_url="https://www.sec.gov/record/a")
        self.blocked([p],"authority-not-independent")
        self.blocked([proof()],"authority-mode-conflict","operator-attested")
    def test_dates_and_explicit_finite_interval(self):
        for k,v in (("valid_from",None),("valid_to",None),("valid_from","2026-12-29"),("valid_to","2026-12-28"),
                    ("valid_to","2027-01-01"),("valid_from","2026-02-30"),("document_date","2026-12-27"),
                    ("received_at","2026-12-28T19:31:00Z"),("received_at","2026-12-28T19:10:00"),
                    ("received_at","2026-12-27T19:10:00Z")):
            p=proof();p["attestations"][0][k]=v;self.blocked([p])
    def test_exact_duplicate_only_and_conflicting_evidence(self):
        p=proof();r=self.check([p,copy.deepcopy(p)])
        self.assertEqual(len(r["registry"]),1)
        q=copy.deepcopy(p);q["attestations"][0].update(attestation_id="fixture:another")
        self.blocked([p,q],"duplicate-evidence-conflict")
        q=copy.deepcopy(p);q["quotes"]["ALPHA"]["price"]=99
        self.blocked([p,q],"duplicate-evidence-conflict")
    def test_overlap_ticker_venue_different_id_and_same_id_alias(self):
        p=proof()
        for q in (
           proof(a=att(iid="fixture-registry:security-999",tag="overlap")),
           proof("BRAVO",1,a=att("BRAVO",tag="overlap")),
           proof("ALPHA",1,mic="XNYS",a=att(mic="XNYS",tag="overlap")),
           proof(a=att(lo="2026-12-24",tag="overlap")),
        ):
            self.blocked([p,q],"overlapping-aliases")
    def test_adjacent_temporal_change_and_ticker_reuse_not_conflated(self):
        previous=proof("OLD",1,"2026-12-24",a=att("OLD",lo="2026-12-23",hi="2026-12-25",obs="2026-12-24",tag="old"))
        current=proof("ALPHA",1,a=att(lo="2026-12-25",tag="current"))
        reuse=proof("OLD",2,a=att("OLD","0000000002","fixture-registry:security-002",
                                      lo="2026-12-25",tag="reuse"))
        r=self.check([previous,current,reuse])
        self.assertEqual(len(r["registry"]),3)
        self.assertEqual([x["instrument_id"] for x in r["registry"] if x["ticker"]=="OLD"],
                         ["fixture-registry:security-001","fixture-registry:security-002"])
        # Same CIK on another share class is not same security.
        cls=proof("CLASSB",1,a=att("CLASSB",iid="fixture-registry:security-003",tag="classb"))
        self.assertEqual(len(self.check([current,cls])["registry"]),2)
    def test_no_disjoint_issuer_change_for_same_stable_id(self):
        previous=proof("OLD",1,"2026-12-24",a=att("OLD",lo="2026-12-23",hi="2026-12-25",obs="2026-12-24",tag="old"))
        q=proof("ALPHA",2,a=att(cik="0000000002",lo="2026-12-25",tag="new"))
        self.blocked([previous,q],"stable-id-issuer-conflict")
    def test_duplicate_attestation_identifier_rejected(self):
        p=proof();q=proof("BRAVO",2,a=att("BRAVO","0000000002","fixture-registry:security-002",tag="alpha"))
        self.blocked([p,q],"duplicate-attestation-id")
    def test_no_partial_registry_on_later_bad_proof(self):
        a=proof();b=proof("BRAVO",2,a=att("BRAVO","0000000002","fixture-registry:security-002",tag="bravo"))
        b["attestations"][0]["valid_to"]=None
        self.blocked([a,b])
    def test_mode_bound_and_invalid_input(self):
        self.blocked([proof()],mode="unknown")
        self.blocked([])
        self.blocked([{}])
        self.blocked([proof()],mode="operator-attested")
        p=proof();p["quotes"]["ALPHA"]["_synthetic"]=True;self.blocked([p],"synthetic-evidence","operator-attested")
        self.assertEqual(assemble([proof()],"2026-12-28T19:30:00","synthetic")["registry"],[])

if __name__=="__main__":
    unittest.main()
