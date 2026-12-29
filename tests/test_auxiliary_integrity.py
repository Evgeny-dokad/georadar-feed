import copy
import hashlib
import io
import json
import unittest
import contextlib
import importlib
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from collectors import publish_feed as pub
from collectors.auxiliary_integrity import auxiliary_digest, auxiliary_material, validate_aux_pair
from collectors.observed_scan import validate_pair as validate_scan_pair

AT = "2026-12-22T14:00:00Z"


def sample():
    quotes = {str(i): {"price": 10} for i in range(3000)}
    latest = {"v": 2, "generated_at": AT, "status": "ok", "n_quotes": len(quotes),
              "quotes": quotes, "indices": {"S&P 500": {"v": 1.0, "chg": -0.0, "tiny": 1e-7}},
              "etfs": {"XLK": {"v": 123.5, "label": "день"}},
              "release": {"id": AT+"-fixture", "digest": hashlib.sha256(
                  json.dumps(quotes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}}
    status = {"v": 1, "generated_at": AT, "status": "ok", "n_quotes": len(quotes),
              "collect_ok": True, "publish_ok": True}
    return latest, status


def proof(latest, status):
    latest["release"]["aux_digest"] = status["aux_digest"] = auxiliary_digest(latest)


class FakePath:
    """In-memory publisher planner input, no Git, file or network mutation."""
    def __init__(self, objects, name=""):
        self.objects, self.name = objects, name

    def __truediv__(self, name):
        return FakePath(self.objects, name)

    def exists(self):
        return self.name in self.objects

    is_file = exists

    def is_symlink(self):
        return False

    def read_bytes(self):
        return json.dumps(self.objects[self.name]).encode()

    def open(self, **kwargs):
        value = self.objects[self.name]
        return io.StringIO(value if isinstance(value, str) else json.dumps(value))


def choose(latest=None, status=None, existing=None):
    supplied = {}
    if latest is not None:
        supplied["latest.json"] = latest
    if status is not None:
        supplied["status.json"] = status
    previous = {"latest.json": existing} if existing is not None else {}
    old, new = FakePath(previous), FakePath(supplied)
    return pub.choose_update(old, {name: new/name for name in supplied})


class AuxiliaryIntegrityTest(unittest.TestCase):
    def test_legacy_and_exact_pair(self):
        l, s = sample()
        self.assertFalse(validate_aux_pair(l, s))
        self.assertEqual(set(choose(l, s)), {"latest.json", "status.json"})
        digest = l["release"]["digest"]
        proof(l, s)
        self.assertTrue(validate_aux_pair(l, s))
        self.assertEqual(set(choose(l, s)), {"latest.json", "status.json"})
        self.assertEqual(l["release"]["digest"], digest)

    def test_both_objects_and_identity_bound(self):
        for mutate in (lambda l: l["indices"]["S&P 500"].update(v=2.0),
                       lambda l: l["etfs"]["XLK"].update(v=999),
                       lambda l: l["release"].update(id=AT+"-replay"),
                       lambda l: l.pop("etfs"), lambda l: l.update(indices=[])):
            with self.subTest(mutate=mutate):
                l, s = sample(); proof(l, s); mutate(l)
                # Existing stocks-only digest still accepts these modified quotes.
                with self.assertRaises(ValueError):
                    validate_aux_pair(l, s)
                with self.assertRaises(pub.Rejected):
                    choose(l, s)

    def test_raw_decimal_and_unicode_material(self):
        l, s = sample()
        expected = ('{"etfs":{"XLK":{"label":"\\u0434\\u0435\\u043d\\u044c","v":123.5}},'
                    '"generated_at":"'+AT+'","indices":{"S&P 500":{"chg":-0.0,"tiny":1e-07,"v":1.0}},'
                    '"release_id":"'+AT+'-fixture","v":1}')
        self.assertEqual(auxiliary_material(l), expected.encode("ascii"))
        self.assertEqual(auxiliary_digest(l), "d8cc5b94f973b4dcb6dc60c69aaac0d909d5415dc1627c7ba908d02aff3f3a32")
        proof(l, s)
        l["indices"]["S&P 500"]["v"] = 1
        self.assertNotEqual(auxiliary_digest(l), s["aux_digest"])

    def test_missing_or_mismatched_proof(self):
        for side in ("release", "status", "mismatch", "failed", "generation", "status_label", "count"):
            with self.subTest(side=side):
                l, s = sample(); proof(l, s)
                if side == "release": l["release"].pop("aux_digest")
                if side == "status": s.pop("aux_digest")
                if side == "mismatch": s["aux_digest"] = "0"*64
                if side == "failed": s["collect_ok"] = False
                if side == "generation": s["generated_at"] = "2026-12-22T14:05:00Z"
                if side == "status_label": s["status"] = "degraded"
                if side == "count": s["n_quotes"] -= 1
                with self.assertRaises(ValueError):
                    validate_aux_pair(l, s)
                with self.assertRaises(pub.Rejected):
                    choose(l, s)

    def test_status_only_and_failed_status(self):
        l, s = sample(); proof(l, s)
        self.assertEqual(set(choose(status=s, existing=l)), {"status.json"})
        s["aux_digest"] = "0"*64
        with self.assertRaises(pub.Rejected):
            choose(status=s, existing=l)
        s["collect_ok"] = False
        with self.assertRaises(pub.Rejected):
            choose(status=s)

    def test_quarantine_derived_status_can_degrade_without_aux_mutation(self):
        l, s = sample(); proof(l, s)
        d = s["aux_digest"]
        l["status"] = s["status"] = "degraded"
        l["n_quotes"] = s["n_quotes"] = 2999
        l["release"].update(candidate_digest=l["release"]["digest"],
                            quarantine_digest="1"*64, digest="2"*64)
        self.assertEqual(auxiliary_digest(l), d)
        self.assertTrue(validate_aux_pair(l, s))

    def test_nonfinite_large_or_dangerous_values_rejected(self):
        for key, val in (("bad", float("nan")), ("bad", 2**53), ("__proto__", 1), ("é", 1)):
            l, _ = sample()
            l["indices"][key] = val
            with self.assertRaises(ValueError):
                auxiliary_digest(l)

    def test_duplicate_auxiliary_key_rejected_at_read(self):
        l, s = sample(); proof(l, s)
        raw = json.dumps(l).replace('"v": 1.0', '"v": 2.0, "v": 1.0')
        with self.assertRaises(pub.Rejected):
            pub.read(FakePath({"x": raw}, "x"))

    def test_empty_objects_are_explicit_not_missing(self):
        l, s = sample()
        l["indices"] = {}; l["etfs"] = {}
        proof(l, s)
        self.assertTrue(validate_aux_pair(l, s))
        self.assertEqual(set(choose(l, s)), {"latest.json", "status.json"})

    def test_explicit_producer_to_publisher_gate(self):
        # Same collector code as CLI; fake source results and capture files in RAM.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collectors"))
        try:
            with patch.dict(sys.modules, {"yfinance": types.ModuleType("yfinance"),
                                          "requests": types.ModuleType("requests")}):
                q = importlib.import_module("quotes_feed")
        finally:
            sys.path.pop(0)
        class Capture(io.StringIO):
            def __exit__(self, *args):
                outputs[self.name] = json.loads(self.getvalue())
                self.close()
        def capture(name, *args, **kwargs):
            out = Capture()
            out.name = name.split("/")[-1]
            return out
        start = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
        finish = "2026-12-22T15:05:00Z"
        rows = [[f"X{i}", 10, 1, 1, 100, None, "", "", "TEST"] for i in range(3002)]
        yq = {f"X{i}": {"price":10,"chg":1,"chg_pct":10,"volume":100,"prev_close":9,
                        "date":"2026-12-22","received_at":"2026-12-22T15:03:00Z"}
              for i in range(3002)}
        legacy_digests = None
        prior = None
        # Legacy, each proof independently, both together, both after quarantine,
        # and failed collection. All source records are fabricated and mocked.
        for aux, scan, enough, regress in ((False, False, True, False),
                                           (True, False, True, False),
                                           (False, True, True, False),
                                           (True, True, True, False),
                                           (True, True, True, True),
                                           (True, True, False, False)):
            with self.subTest(aux=aux, scan=scan, enough=enough, regress=regress):
                outputs = {}
                current_rows = rows if enough else []
                current_yq = copy.deepcopy(yq) if enough else {}
                if regress:
                    current_yq["X3001"]["date"] = "2026-12-21"
                current_finish = "2026-12-22T15:06:00Z" if regress else finish
                coverage = {"market_denominator": None, "complete_market_verified": False,
                            "unique_admitted": len(current_rows),
                            "unique_admitted_by_source_exchange": {
                                "screener:nasdaq": {"unique_admitted": len(current_rows)}}}
                with patch.object(q,"NOW",start), patch.object(q,"utcnow",return_value=current_finish), \
                        patch.object(q,"errors",[]), patch.object(q,"missing",[]), \
                        patch.object(q.market_scan,"scan",return_value=current_rows), \
                        patch.object(q.market_scan,"coverage",coverage), \
                        patch.object(q.market_scan,"notes",[]), patch.object(q.market_scan,"source","Nasdaq"), \
                        patch.object(q,"yahoo_batch",return_value=current_yq), \
                        patch.object(q,"index_changes",return_value={"Nasdaq":{"v":1.0}}), \
                        patch.object(q,"batch_changes",return_value={"XLK":{"v":2.0}}), \
                        patch.object(q,"usdils",return_value={}), patch.object(q,"load_hist",return_value=None), \
                        patch.object(q.os,"makedirs"), patch.object(q,"open",capture,create=True), \
                        contextlib.redirect_stdout(io.StringIO()):
                    if enough:
                        if aux or scan:
                            q.main(observed_scan_proof=scan, auxiliary_proof=aux)
                        else:
                            q.main()
                    else:
                        with self.assertRaises(SystemExit):
                            q.main(observed_scan_proof=True, auxiliary_proof=True)
                if enough:
                    l, s = outputs["latest.json"], outputs["status.json"]
                    self.assertEqual(validate_aux_pair(l,s), aux)
                    self.assertEqual(validate_scan_pair(l,s), scan)
                    self.assertEqual(set(choose(l,s)), {"latest.json","status.json"})
                    digests = (l["release"]["digest"], l["release"]["fx_digest"], s["fx_digest"])
                    if not aux and not scan:
                        legacy_digests = digests
                        prior = copy.deepcopy(l)
                    elif not regress:
                        self.assertEqual(digests, legacy_digests)
                    if aux:
                        broken = copy.deepcopy(l)
                        broken["etfs"]["XLK"]["v"] = 3.0
                        with self.assertRaises(pub.Rejected):
                            choose(broken,s)
                    if scan:
                        broken = copy.deepcopy(l)
                        broken["observed_scan"]["published_prices"] -= 1
                        with self.assertRaises(pub.Rejected):
                            choose(broken,s)
                    if aux and scan:
                        broken = copy.deepcopy(s)
                        broken["aux_digest"], broken["scan_digest"] = broken["scan_digest"], broken["aux_digest"]
                        with self.assertRaises(pub.Rejected):
                            choose(l,broken)
                    if regress:
                        # Real publisher planner, derived output paths backed by RAM only.
                        supplied = FakePath({"latest.json": l, "status.json": s})
                        previous = FakePath({"latest.json": prior})
                        def derived(_directory, latest, status, archive):
                            result = FakePath({"latest.json": latest, "status.json": status,
                                               pub.QUARANTINE: archive})
                            return {name: result/name for name in result.objects}
                        with patch.object(pub,"write_derived",side_effect=derived):
                            selected=pub.choose_update(previous, {
                                "latest.json": supplied/"latest.json",
                                "status.json": supplied/"status.json"}, FakePath({}))
                        latest=pub.read(selected["latest.json"])
                        status=pub.read(selected["status.json"])
                        archive=pub.read(selected[pub.QUARANTINE])
                        self.assertTrue(validate_aux_pair(latest,status))
                        self.assertTrue(validate_scan_pair(latest,status))
                        self.assertEqual(latest["observed_scan"]["collected_prices"],3002)
                        self.assertEqual(latest["observed_scan"]["published_prices"],3001)
                        self.assertEqual(latest["observed_scan"]["omitted_after_collection"],1)
                        self.assertEqual(latest["observed_scan"]["date_only_prices"],3001)
                        self.assertEqual(latest["release"]["aux_digest"],l["release"]["aux_digest"])
                        self.assertNotEqual(latest["release"]["scan_digest"],l["release"]["scan_digest"])
                        self.assertEqual(latest["release"]["fx_digest"],l["release"]["fx_digest"])
                        self.assertNotIn("X3001",latest["quotes"])
                        self.assertEqual(archive["records"]["X3001"],prior["quotes"]["X3001"])
                else:
                    self.assertNotIn("latest.json",outputs)
                    self.assertNotIn("aux_digest",outputs["status.json"])
                    self.assertNotIn("scan_digest",outputs["status.json"])
