"""Optional observed scan pipeline, fabricated symbols only."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
import test_quote_producer as fixture
from observed_scan import validate_pair, bind
from publish_feed import choose_update, Rejected


class ScanProof(unittest.TestCase):
    def pair(self, **kw):
        return fixture.ProducerTest().run_fixture(scan_proof=True, **kw)

    def write(self, directory, pair):
        return {name: self.put(directory/name, obj) for name,obj in pair.items()}

    def put(self,path,obj):
        path.write_text(json.dumps(obj,ensure_ascii=False,separators=(",",":")))
        return path

    def test_optional_producer_publication_and_quarantine(self):
        prior=self.pair(finish="2026-12-22T15:04:00Z")
        current=self.pair(past_last=1)
        a,b=current["latest.json"],current["status.json"]
        self.assertTrue(validate_pair(a,b))
        self.assertEqual(a["observed_scan"]["observed_candidates"],3002)
        self.assertEqual(a["observed_scan"]["collected_prices"],3002)
        self.assertFalse(a["observed_scan"]["complete_market_verified"])
        self.assertIsNone(a["observed_scan"]["market_denominator"])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); old=root/"old"; new=root/"new"; old.mkdir();new.mkdir()
            self.write(old,prior)
            selected=choose_update(old,self.write(new,current),root/"derived")
            latest=json.loads(selected["latest.json"].read_text())
            status=json.loads(selected["status.json"].read_text())
            self.assertTrue(validate_pair(latest,status))
            self.assertEqual(latest["observed_scan"]["collected_prices"],3002)
            self.assertEqual(latest["observed_scan"]["published_prices"],3001)
            self.assertEqual(latest["observed_scan"]["omitted_after_collection"],1)
            self.assertEqual(latest["observed_scan"]["date_only_prices"],3001)
            self.assertNotEqual(latest["release"]["digest"],a["release"]["digest"])
            self.assertNotEqual(latest["release"]["scan_digest"],a["release"]["scan_digest"])
            self.assertEqual(latest["release"]["fx_digest"],a["release"]["fx_digest"])
            self.assertFalse("X3001" in latest["quotes"])
            # Exact cross-language proof fixture can be recreated by this test.
            # Only a checksum of the generic observed scan is logged, no prices/list.
            print("SCR16_DERIVED_SCAN_DIGEST",latest["release"]["scan_digest"])
            print("SCR16_DERIVED_QUOTE_DIGEST",latest["release"]["digest"])

    def test_legacy_and_invalid_pair_fail_closed(self):
        legacy=fixture.ProducerTest().run_fixture()
        self.assertFalse(validate_pair(legacy["latest.json"],legacy["status.json"]))
        pair=self.pair()
        for kind in ("count","digest","status","denom","forged-original","duplicate"):
            broken=copy.deepcopy(pair)
            a,b=broken["latest.json"],broken["status.json"]
            if kind=="count":a["observed_scan"]["published_prices"]-=1
            if kind=="digest":a["release"]["scan_digest"]="0"*64
            if kind=="status":del b["scan_digest"]
            if kind=="denom":a["observed_scan"]["market_denominator"]=7370
            if kind=="forged-original":
                a["observed_scan"]["collected_prices"]+=1
                a["observed_scan"]["eligible_candidates"]+=1
                a["observed_scan"]["observed_candidates"]+=1
                a["observed_scan"]["unique_by_source_exchange"]["screener:nasdaq"]+=1
                a["observed_scan"]["omitted_after_collection"]+=1
                with self.assertRaises(ValueError):bind(a,b,a["observed_scan"])
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp);old=root/"old";new=root/"new";old.mkdir();new.mkdir()
                files=self.write(new,broken)
                if kind=="duplicate":
                    path=files["latest.json"]
                    path.write_text(path.read_text().replace('"observed_scan":','"observed_scan":null,"observed_scan":',1))
                with self.assertRaises(Rejected,msg=kind):
                    choose_update(old,files)
