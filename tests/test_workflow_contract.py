"""Static CI intent checks: no live runs, no provider calls."""
import re
from pathlib import Path
import unittest
ROOT=Path(__file__).resolve().parents[1]
class WorkflowContract(unittest.TestCase):
    def test_schedule_unchanged(self):
        y=(ROOT/".github/workflows/quotes-feed.yml").read_text()
        self.assertEqual(re.findall(r'cron: "([^"]+)"',y),["3 12 * * 1-5","33 13 * * 1-5","3 15 * * 1-5","3 17 * * 1-5","3 19 * * 1-5","3 21 * * 1-5","33 23 * * 1-5"])
        self.assertIn("group: quotes-loop",y)
        self.assertIn("cancel-in-progress: false",y)
        self.assertIn("queue: max",y)
        self.assertLess(y.index("reserve_guard.py preflight"),y.index("group: quotes-loop"))
        self.assertLess(y.index("group: quotes-loop"),y.index("reserve_guard.py reserve"))
        self.assertIn('rm -f feed/latest.json feed/market_hist.json feed/status.json',y)
        self.assertIn("PUBLISHED_SNAPSHOT_DIR",y)
        self.assertEqual(y.count("calendar_open=$(python3 collectors/market_calendar.py)"),2)
        self.assertLess(y.index("calendar_open=$(python3 collectors/market_calendar.py)"),y.index("python collectors/quotes_feed.py"))
    def test_map_uses_same_safe_publisher(self):
        y=(ROOT/".github/workflows/map-feed.yml").read_text()
        self.assertIn("collectors/publish_feed.sh feed/map.json",y)
        self.assertIn('cron: "19 */4 * * *"',y)
    def test_drive_not_enabled_by_default(self):
        y=(ROOT/".github/workflows/quotes-feed.yml").read_text()
        self.assertIn("vars.DRIVE_DELIVERY_ENABLED || 'false'",y)
        self.assertIn('elif [ "$DRIVE_DELIVERY_ENABLED" = "true" ]',y)
if __name__=="__main__":unittest.main()
