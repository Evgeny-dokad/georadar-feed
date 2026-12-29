"""DATA-16: exact directory response diagnosis without weakening eligibility."""
import hashlib
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_market_scan_coverage import m

N=b"Symbol|Security Name|ETF|Test Issue\r\nAAA|Alpha|N|N\r\n"
O=b"ACT Symbol|Security Name|ETF|Test Issue|Exchange\r\nBBB|Beta|N|N|N\r\n"


def response(body, text=None):
    return SimpleNamespace(content=body, text=body.decode("latin-1") if text is None else text,
                           raise_for_status=lambda: None)


class DirectoryResponseTest(unittest.TestCase):
    def setup_mock(self, pair):
        m.notes.clear()
        m.coverage.clear()
        with patch.object(m.requests, "get", side_effect=pair, create=True) as get:
            out=m.symdir()
        self.assertEqual(get.call_count, 2)
        return out

    def test_bom_latin1_misdecode_only_encoding_marker(self):
        rows=self.setup_mock([response(b"\xef\xbb\xbf"+N),response(b"\xef\xbb\xbf"+O)])
        self.assertEqual([x[0] for x in rows], ["AAA","BBB"])
        self.assertEqual(m.notes, [])

    def test_no_bom_same_actual_text_contract(self):
        rows=self.setup_mock([response(N),response(O)])
        self.assertEqual([x[0] for x in rows], ["AAA","BBB"])
        self.assertEqual(m.notes, [])

    def test_html_with_embedded_pipe_header_does_not_pass(self):
        body=b"<html>access denied DO_NOT_ECHO</html>\n"+N
        rows=self.setup_mock([response(body),response(O)])
        self.assertEqual([x[0] for x in rows], ["BBB"])
        self.assertEqual(len(m.notes), 1)
        note=m.notes[0]
        self.assertIn("missing-required-header", note)
        self.assertIn("format=html", note)
        self.assertIn("bytes="+str(len(body)), note)
        self.assertIn(hashlib.sha256(body).hexdigest(), note)
        self.assertNotIn("DO_NOT_ECHO", note)

    def test_missing_duplicate_and_invalid_bom(self):
        for body,code in [(b"", "empty-directory"),
                          (b"Symbol|Symbol|Security Name|ETF|Test Issue\nA|B|C|N|N","duplicate-header"),
                          (b"\xef\xbb\xbf\xff"+N,"invalid-utf8-bom"),
                          (b"\xef\xbb\xbf\xef\xbb\xbf"+N,"missing-required-header")]:
            with self.subTest(code=code):
                rows=self.setup_mock([response(body),response(O)])
                self.assertEqual([r[0] for r in rows],["BBB"])
                self.assertTrue(any(code in n for n in m.notes))

    def test_bom_does_not_weaken_flags_and_unknown_exchange(self):
        bad=b"ACT Symbol|Security Name|ETF|Test Issue|Exchange\nBAD|Corp||N|N\nUNK|Corp|N|N|?\nETF|Fund|Y|N|N\n"
        rows=self.setup_mock([response(N),response(b"\xef\xbb\xbf"+bad)])
        self.assertEqual([x[0] for x in rows],["AAA"])
        self.assertTrue(any("no-eligible-rows" in n for n in m.notes))

    def test_transport_error_no_response_text_no_extra_requests(self):
        rows=self.setup_mock([RuntimeError("DO_NOT_ECHO"),response(O)])
        self.assertEqual([x[0] for x in rows],["BBB"])
        self.assertEqual(m.notes,["symbol directory nasdaqlisted.txt: RuntimeError"])


if __name__ == "__main__":
    unittest.main()
