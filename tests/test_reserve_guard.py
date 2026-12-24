import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from collectors import reserve_guard as g

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
DAY = "2026-12-22"

def snapshot(now=NOW, count=3000, day=DAY, age=60, ok=True):
    ts = (now-timedelta(seconds=age)).isoformat()
    return ({"generated_at": ts, "quotes": {str(i): {"source_at_kind":"bar_date","source_at":day} for i in range(count)}},
            {"generated_at": ts, "status":"degraded", "collect_ok":ok,"publish_ok":True})

class GuardTest(unittest.TestCase):
    def test_fresh_stale_and_future(self):
        self.assertTrue(g.recent(*snapshot(), NOW))
        self.assertFalse(g.recent(*snapshot(age=900), NOW))
        self.assertFalse(g.recent(*snapshot(age=-1), NOW))
        self.assertFalse(g.recent(*snapshot(day="2026-12-21"), NOW))
        self.assertFalse(g.recent(*snapshot(count=2999), NOW))
        self.assertFalse(g.recent(*snapshot(ok=False), NOW))
    def test_actual_source_not_job_clock(self):
        l,s=snapshot()
        l["quotes"]["0"]["source_at_kind"]="unknown"
        self.assertFalse(g.recent(l,s,NOW))
    def test_mismatch_and_publication_failure(self):
        l,s=snapshot();s["generated_at"]="2026-12-21T00:00:00Z"
        self.assertFalse(g.recent(l,s,NOW))
        l,s=snapshot();s["publish_ok"]=False
        self.assertFalse(g.recent(l,s,NOW))
    def test_primary_waits_without_dropping_scheduled_run(self):
        self.assertEqual(g.primary_delay(*snapshot(age=200), NOW),700)
        self.assertEqual(g.primary_delay(*snapshot(age=901), NOW),0)
    def test_reserve_race_rechecked_inside_job(self):
        current={"id":1,"status":"in_progress","created_at":NOW.isoformat()}
        with patch.dict(os.environ, {"GITHUB_RUN_ID":"1"}), patch.object(g,"runs",return_value=[current]), patch.object(g,"snapshot",return_value=snapshot(age=901)):
            self.assertEqual(g.decide("preflight", NOW)[0],"proceed")
            with patch.object(g,"runs",return_value=[current,{"id":2,"status":"queued"}]):
                self.assertIn("skip",g.decide("reserve", NOW)[0])
            with patch.object(g,"snapshot",return_value=snapshot()):
                self.assertIn("skip",g.decide("reserve", NOW)[0])
    def test_pending_and_api_failure_raises(self):
        self.assertEqual(len(g.active_runs([{"id":1,"status":"in_progress"},{"id":2,"status":"queued"},{"id":3,"status":"completed"}],1)),1)
        with patch.dict(os.environ, {"GITHUB_RUN_ID":"1"}), patch.object(g,"runs",side_effect=OSError):
            with self.assertRaises(OSError):g.decide("preflight",NOW)
    def test_expired_queue_request(self):
        current={"id":1,"status":"in_progress","created_at":(NOW-timedelta(minutes=31)).isoformat()}
        with patch.dict(os.environ,{"GITHUB_RUN_ID":"1"}),patch.object(g,"runs",return_value=[current]):
            self.assertIn("expired",g.decide("reserve",NOW)[0])
    def test_calendar_window_weekend_and_after_hours(self):
        self.assertFalse(g.window(datetime(2026,12,26,15,tzinfo=timezone.utc)))
        self.assertFalse(g.window(datetime(2026,12,23,2,tzinfo=timezone.utc)))
        self.assertTrue(g.window(NOW))
        self.assertFalse(g.window(datetime(2026,12,25,15,tzinfo=timezone.utc)))
        self.assertTrue(g.window(datetime(2026,12,24,18,20,tzinfo=timezone.utc)))
        self.assertFalse(g.window(datetime(2026,12,24,22,5,tzinfo=timezone.utc)))
        with self.assertRaises(ValueError):g.window(datetime(2028,1,3,15,tzinfo=timezone.utc))

if __name__ == "__main__":unittest.main()
