import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from collectors import publish_feed as p
from collectors import publish_diagnostics as d
import test_publish_feed as fixture_module
from test_publish_feed import status, save, T1, T2

class DiagnosticTest(unittest.TestCase):
    def test_aggregate_only_and_allowlist(self):
        old={"quotes":{"SECRET_SYMBOL":{"source_at_kind":"bar_date","source_at":"2026-12-22","bar_date":"2026-12-22"},"B":{"source_at_kind":"bar_date","source_at":"2026-12-22","bar_date":"2026-12-22"}}}
        new={"quotes":{"SECRET_SYMBOL":{"source_at_kind":"bar_date","source_at":"2026-12-21","bar_date":"2026-12-21"},"B":{}}}
        with self.assertRaises(p.Rejected) as err:
            p.validate_source_day_progress(new,old)
        diag=d.normalized(d.REASONS[str(err.exception)],err.exception.counts)
        self.assertEqual(diag,{"category":"source_day_regression","known_day_regressions":1,"unknown_day_regressions":1})
        self.assertNotIn("SECRET_SYMBOL",json.dumps(diag))
        self.assertEqual(d.normalized("SECRET_TOKEN"),{"category":"diagnostic_unavailable"})

    def test_publisher_failure_status_propagation(self):
        fixture=fixture_module.PublisherTest("test_success_and_duplicate_idempotence")
        fixture.setUp()
        try:
            snap=fixture.root/"snap";snap.mkdir()
            rev=fixture.rev()
            inputs=fixture.release(); inputs["latest.json"].write_text("bad secret token")
            captured=io.StringIO()
            with contextlib.redirect_stderr(captured):
                self.assertEqual(p.publish(inputs,str(fixture.repo),wait=lambda _:None,snapshot_dir=snap),2)
            self.assertEqual(fixture.rev(),rev)
            self.assertIn("invalid_input",captured.getvalue())
            self.assertNotIn("secret token",captured.getvalue())
            self.assertEqual(d.read_failure(snap),{"category":"invalid_input"})
            feed=fixture.root/"feed";feed.mkdir()
            save(feed/"status.json",status(T2))
            script=Path(p.__file__).with_name("status_failure.py")
            subprocess.run([sys.executable,str(script),"publish-failed",str(snap)],cwd=fixture.root,check=True)
            out=json.loads((feed/"status.json").read_text())
            self.assertTrue(out["collect_ok"]);self.assertFalse(out["publish_ok"])
            self.assertEqual(out["n_quotes"],0)
            self.assertEqual(out["publish_diagnostic"],{"category":"invalid_input"})
            self.assertEqual(p.publish({"status.json":feed/"status.json"},str(fixture.repo),wait=lambda _:None),0)
            self.assertEqual(fixture.get("latest.json")["generated_at"],T1)
            self.assertEqual(fixture.get("status.json")["publish_diagnostic"],{"category":"invalid_input"})
        finally:
            fixture.tearDown()

    def test_retries_do_not_log_io_exception(self):
        with tempfile.TemporaryDirectory() as td:
            snap=Path(td)
            log=io.StringIO()
            with patch.object(p,"git",side_effect=OSError("SECRET_URL")),contextlib.redirect_stderr(log):
                self.assertEqual(p.publish({},"local",wait=lambda _:None,attempts=2,snapshot_dir=snap),1)
            self.assertNotIn("SECRET_URL",log.getvalue())
            self.assertEqual(d.read_failure(snap),{"category":"git_or_io_retries_exhausted"})

    def test_untrusted_diagnostic_is_filtered(self):
        with tempfile.TemporaryDirectory() as td:
            snap=Path(td);(snap/d.FILENAME).write_text(json.dumps({"category":"source_day_regression","known_day_regressions":2,"unknown_day_regressions":-2,"token":"SECRET"}))
            self.assertEqual(d.read_failure(snap),{"category":"source_day_regression","known_day_regressions":2})
            (snap/d.FILENAME).write_text(json.dumps({"category":"SECRET"}))
            self.assertEqual(d.read_failure(snap),{"category":"diagnostic_unavailable"})

if __name__ == "__main__":
    unittest.main()
