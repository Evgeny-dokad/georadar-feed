from datetime import datetime, timezone
import unittest
from collectors.market_calendar import collection_window, history_window, session

def t(s):
    return datetime.fromisoformat(s.replace("Z","+00:00"))

class CalendarTest(unittest.TestCase):
    def test_schedule(self):
        for stamp, expected in (
            ("2026-12-24T14:29:00Z","pre"),
            ("2026-12-24T14:30:00Z","regular"),
            ("2026-12-24T17:59:59Z","regular"),
            ("2026-12-24T18:05:00Z","post"),
            ("2026-12-24T22:00:00Z","closed"),
            ("2026-12-25T15:00:00Z","closed"),
            ("2026-12-28T14:30:00Z","regular"),
            ("2027-11-26T18:00:00Z","post"),
            ("2027-12-24T15:00:00Z","closed"),
            ("2027-07-07T13:30:00Z","regular"), # DST
            ("2027-07-07T20:00:00Z","post"),
        ):
            self.assertEqual(session(t(stamp))[0],expected,stamp)
    def test_history_guard(self):
        for stamp, expected in (
            ("2026-12-24T18:19:59Z",False),
            ("2026-12-24T18:20:00Z",True),
            ("2026-12-25T21:40:00Z",False),
            ("2026-12-23T21:19:59Z",False),
            ("2026-12-23T21:20:00Z",True),
        ):
            self.assertEqual(history_window(session(t(stamp))[1]),expected,stamp)
    def test_unknown_coverage_never_guesses(self):
        with self.assertRaises(ValueError): session(t("2028-01-03T15:00:00Z"))
        with self.assertRaises(ValueError): collection_window(t("2028-01-03T15:00:00Z"))
