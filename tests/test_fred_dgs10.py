import unittest
from datetime import datetime, date, timezone
from collectors.fred_dgs10 import build, collect, FRED, H15

# Synthetic minimal HTML uses the documented current H.15 table layout.
HTML = b"""<html><p>Release date: December 23, 2026</p><table>
<tr><th>Instruments</th><th>2026<br>Dec<br>21</th><th>2026<br>Dec<br>22</th></tr>
<tr><th>Treasury constant maturities</th><td></td><td></td></tr>
<tr><th>Nominal <a>9</a></th><td></td><td></td></tr>
<tr><th>10-year</th><td>4.11</td><td>4.12</td></tr>
<tr><th>Inflation indexed <a>10</a></th><td></td><td></td></tr>
<tr><th>10-year</th><td>2.10</td><td>2.11</td></tr>
</table></html>"""
CSV = b"observation_date,DGS10\n2026-12-21,4.11\n2026-12-22,4.12\n2026-12-23,.\n"
NOW = datetime(2026, 12, 26, 17, tzinfo=timezone.utc)
FLOOR = date(2026, 12, 12)


class FredTests(unittest.TestCase):
    def check(self, csv=CSV, html=HTML, now=NOW):
        return build(csv, html, now, FLOOR)

    def test_contract(self):
        x = self.check()
        self.assertEqual((x["value_percent"], x["observation_date"], x["h15_release_date"]),
                         ("4.12", "2026-12-22", "2026-12-23"))
        self.assertEqual(x["received_at"], NOW.isoformat())
        self.assertEqual(x["kind"], "official_daily_reference")
        self.assertFalse(x["live"])
        self.assertEqual(len(x["fred_sha256"]), 64)

    def test_collect(self):
        seen = []
        def get(url):
            seen.append(url)
            return HTML if url == H15 else CSV
        self.assertEqual(collect(get, lambda: NOW), self.check())
        self.assertEqual(seen[1], H15)
        self.assertTrue(seen[0].startswith(FRED + "?id=DGS10&"))

    def test_wrong_series(self):
        with self.assertRaises(ValueError):
            self.check(CSV.replace(b"DGS10", b"DGS30"))

    def test_conflict(self):
        with self.assertRaises(ValueError):
            self.check(html=HTML.replace(b"4.11", b"4.13"))

    def test_latest_mismatch(self):
        with self.assertRaises(ValueError):
            self.check(CSV.replace(b"2026-12-23,.", b"2026-12-23,4.12"))

    def test_no_nominal(self):
        with self.assertRaises(ValueError):
            self.check(html=HTML.replace(b"Nominal", b"Other"))

    def test_duplicate_nominal_ten_year(self):
        with self.assertRaises(ValueError):
            self.check(html=HTML.replace(b"<tr><th>Inflation indexed", b"<tr><th>10-year</th><td>4.11</td><td>4.12</td></tr><tr><th>Inflation indexed"))

    def test_wrong_release(self):
        with self.assertRaises(ValueError):
            self.check(html=HTML.replace(b"December 23", b"December 27"))

    def test_duplicate_fred(self):
        with self.assertRaises(ValueError):
            self.check(CSV + b"2026-12-22,4.12\n")

    def test_missing_date(self):
        with self.assertRaises(ValueError):
            self.check(html=HTML.replace(b"Release date:", b"Other date:"))

    def test_bad_numeric(self):
        for val in (b"NaN", b"4.12%", b"999", b"1e1"):
            with self.subTest(val=val), self.assertRaises(ValueError):
                self.check(CSV.replace(b"4.12", val))

    def test_weekend_rejected(self):
        with self.assertRaises(ValueError):
            self.check(CSV.replace(b"2026-12-22", b"2026-12-20"),
                       HTML.replace(b"Dec<br>22", b"Dec<br>20"))

    def test_receipt_timezone(self):
        with self.assertRaises(ValueError):
            self.check(now=NOW.replace(tzinfo=None))


if __name__ == "__main__":
    unittest.main()
