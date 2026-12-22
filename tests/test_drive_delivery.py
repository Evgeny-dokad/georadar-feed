import json
import tempfile
import unittest
from pathlib import Path

from collectors.drive_delivery import DeliveryError, deliver, quote_digest, _md5


IDS = {"latest.json": "synthetic_quote_id", "status.json": "synthetic_status_id"}


def documents(stamp, *, failed=False):
    quotes = {"FAKE": {"price": 10.0, "source_at": "2026-12-22", "source_at_kind": "bar_date"}}
    latest = dict(v=2, generated_at=stamp, n_quotes=1, quotes=quotes, status="ok",
                  release=dict(id="synthetic-" + stamp, digest=quote_digest(quotes)))
    status = dict(v=1, generated_at=stamp, collect_ok=not failed,
                  status="degraded" if failed else "ok", n_quotes=0 if failed else 1)
    return {"latest.json": json.dumps(latest).encode(), "status.json": json.dumps(status).encode()}


class FakeDrive:
    def __init__(self, docs):
        self.docs = {IDS[name]: data for name, data in docs.items()}
        self.names = {val: key for key, val in IDS.items()}
        self.versions = {file_id: 1 for file_id in self.docs}
        self.calls = []
        self.fail_before = None
        self.fail_after = None
        self.bad_name = None

    def metadata(self, file_id):
        return dict(id=file_id, name=self.bad_name or self.names[file_id], trashed=False,
                    mimeType="text/plain", version=str(self.versions[file_id]),
                    md5Checksum=_md5(self.docs[file_id]), capabilities={"canEdit": True})

    def read(self, file_id):
        return self.docs[file_id]

    def overwrite(self, file_id, data, mime):
        self.calls.append(file_id)
        if file_id == self.fail_before:
            raise OSError("network")
        self.docs[file_id] = data
        self.versions[file_id] += 1
        if file_id == self.fail_after:
            raise OSError("network")


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old = documents("2026-12-22T17:00:00Z")
        self.new = documents("2026-12-22T17:15:00Z")
        self.client = FakeDrive(self.old)

    def put(self, docs):
        for name, data in docs.items():
            Path(self.tmp.name, name).write_bytes(data)

    def run_delivery(self, docs=None, ids=IDS):
        self.put(docs or self.new)
        return deliver(self.client, self.tmp.name, ids, min_quotes=1)

    def test_full_delivery_and_repeat_idempotence(self):
        self.assertEqual(set(self.run_delivery().values()), {"updated"})
        self.assertEqual(self.client.calls, list(IDS.values()))
        self.assertEqual(set(self.run_delivery().values()), {"unchanged"})
        self.assertEqual(self.client.calls, list(IDS.values()))

    def test_invalid_digest_never_writes(self):
        latest = json.loads(self.new["latest.json"])
        latest["release"]["digest"] = "invalid"
        self.new["latest.json"] = json.dumps(latest).encode()
        with self.assertRaises(DeliveryError):
            self.run_delivery()
        self.assertFalse(self.client.calls)

    def test_mismatch_never_writes(self):
        self.new["status.json"] = self.old["status.json"]
        with self.assertRaises(DeliveryError):
            self.run_delivery()
        self.assertFalse(self.client.calls)

    def test_failed_collection_preserves_latest(self):
        failed = documents("2026-12-22T17:15:00Z", failed=True)
        failed["latest.json"] = self.old["latest.json"]
        self.run_delivery(failed)
        self.assertEqual(self.client.calls, [IDS["status.json"]])
        self.assertEqual(self.client.docs[IDS["latest.json"]], self.old["latest.json"])

    def test_network_failure_leaves_existing_file(self):
        self.client.fail_before = IDS["latest.json"]
        with self.assertRaises(DeliveryError):
            self.run_delivery()
        self.assertEqual(self.client.docs[IDS["latest.json"]], self.old["latest.json"])
        self.assertEqual(self.client.docs[IDS["status.json"]], self.old["status.json"])

    def test_network_response_lost_after_success(self):
        self.client.fail_after = IDS["latest.json"]
        self.assertEqual(self.run_delivery()["latest.json"], "updated")

    def test_partial_write_repairs_on_retry_without_rollback(self):
        self.client.fail_before = IDS["status.json"]
        with self.assertRaises(DeliveryError):
            self.run_delivery()
        self.assertEqual(self.client.docs[IDS["latest.json"]], self.new["latest.json"])
        self.assertEqual(self.client.docs[IDS["status.json"]], self.old["status.json"])
        self.client.fail_before = None
        self.assertEqual(self.run_delivery(), {"latest.json": "unchanged", "status.json": "updated"})

    def test_newer_remote_never_overwritten(self):
        self.client = FakeDrive(self.new)
        with self.assertRaises(DeliveryError):
            self.run_delivery(self.old)
        self.assertFalse(self.client.calls)

    def test_duplicate_target_blocked(self):
        with self.assertRaises(DeliveryError):
            self.run_delivery(ids=dict.fromkeys(IDS, IDS["latest.json"]))
        self.assertFalse(self.client.calls)

    def test_wrong_target_blocked(self):
        self.client.bad_name = "test-only.json"
        with self.assertRaises(DeliveryError):
            self.run_delivery()
        self.assertFalse(self.client.calls)

    def test_same_timestamp_different_content_blocked(self):
        same = json.loads(self.old["status.json"])
        same["errors"] = ["synthetic"]
        self.old["status.json"] = json.dumps(same).encode()
        with self.assertRaises(DeliveryError):
            self.run_delivery(self.old)
        self.assertFalse(self.client.calls)


if __name__ == "__main__":
    unittest.main()
