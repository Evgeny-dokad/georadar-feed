import base64
import contextlib
import hashlib
import http.client
from email.message import Message
import io
import json
import pathlib
import tempfile
import unittest
import urllib.error

from collectors import openfigi as f
from collectors import openfigi_receipt as receipt

FIX = pathlib.Path(__file__).parent / "fixtures" / "openfigi_generic_20261229"
REQ = (FIX / "request.json").read_bytes()
RESP = (FIX / "response.json").read_bytes()
META = json.loads((FIX / "meta.json").read_text())


class FakeResponse:
    def __init__(self, body=RESP, status=200, url=receipt.URL, headers=None):
        self.body = body
        self.status = status
        self.url = url
        self.headers = {"Content-Type": "application/json; charset=utf-8"} if headers is None else headers
        self.bounds = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def geturl(self):
        return self.url

    def read(self, n):
        self.bounds.append(n)
        return self.body[:n]


class FakeOpener:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []

    def open(self, req, *, timeout):
        self.calls.append((req, timeout))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def clock(start=META["request_at"], end=META["received_at"]):
    seq = iter((start, end))
    return lambda: next(seq)


def fetch(outcome=None, jobs=REQ, timer=None):
    op = FakeOpener(FakeResponse() if outcome is None else outcome)
    out = f.fetch_preview(jobs, opener=op, clock=timer or clock())
    return out, op


class OpenFigiFetchTests(unittest.TestCase):
    def assert_blocked(self, out, code):
        self.assertEqual(out["state"], "blocked")
        self.assertEqual(out["code"], code)
        self.assertFalse(out["registry_admission"])
        self.assertFalse(out["write_enabled"])
        self.assertNotIn("receipt", out)
        self.assertNotIn("preview", out)

    def test_exact_mock_transport_and_real_generic_receipt_replay(self):
        resp = FakeResponse()
        out, op = fetch(resp)
        self.assertEqual(out["state"], "candidate-only-preview")
        self.assertEqual(len(op.calls), 1)
        req, timeout = op.calls[0]
        self.assertEqual(req.full_url, receipt.URL)
        self.assertEqual(req.data, REQ)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(timeout, f.TIMEOUT)
        self.assertEqual(dict(req.header_items()), {"Content-type": "application/json", "Accept": "application/json"})
        self.assertEqual(resp.bounds, [receipt.MAX_RESPONSE + 1])
        r = out["receipt"]
        self.assertEqual(r["metadata"], META)
        self.assertEqual(base64.b64decode(r["request_b64"], validate=True), REQ)
        self.assertEqual(base64.b64decode(r["response_b64"], validate=True), RESP)
        self.assertEqual(hashlib.sha256(RESP).hexdigest(), r["metadata"]["response_sha256"])
        self.assertEqual(out["preview"]["rows"][0]["ticker"], "KO")
        self.assertEqual(out["preview"]["skipped"], {"no-result": 1})
        self.assertEqual(out["preview"], receipt.preview(REQ, RESP, META, META["received_at"], "caller-receipt"))
        self.assertFalse(out["registry_admission"])
        self.assertFalse(out["write_enabled"])

    def test_invalid_jobs_stop_before_network(self):
        for jobs in (b"", b"[]", b"x"*(receipt.MAX_REQUEST+1),
                     b'[{"idType":"TICKER","idValue":"KO"}]'):
            out, op = fetch(jobs=jobs)
            self.assert_blocked(out, "request-invalid")
            self.assertEqual(op.calls, [])
        j = json.loads(REQ); j[0]["currency"] = "EUR"
        out, op = fetch(jobs=json.dumps(j).encode())
        self.assert_blocked(out, "request-invalid")
        self.assertEqual(op.calls, [])

    def test_no_retry_on_http_rate_limit_or_transport_failure(self):
        for status in (301, 403, 429, 500, 503):
            err = urllib.error.HTTPError(receipt.URL, status, "untrusted message", {}, None)
            out, op = fetch(err)
            self.assert_blocked(out, "rate-limit-stop" if status == 429 else "http-status-stop")
            self.assertEqual(out["http_status"], status)
            self.assertEqual(len(op.calls), 1)
        out, op = fetch(TimeoutError("untrusted transport message"))
        self.assert_blocked(out, "transport-unavailable")
        self.assertEqual(len(op.calls), 1)
        class Incomplete(FakeResponse):
            def read(self, n):
                raise http.client.IncompleteRead(b"partial", n)
        out, op = fetch(Incomplete())
        self.assert_blocked(out, "transport-unavailable")
        self.assertEqual(len(op.calls), 1)

    def test_response_status_url_headers_and_size(self):
        for response, code in [
            (FakeResponse(status=429), "rate-limit-stop"),
            (FakeResponse(url=receipt.URL+"/"), "response-url-conflict"),
            (FakeResponse(headers={"Content-Type":"text/html"}), "response-content-type"),
            (FakeResponse(headers={"Content-Type":"application/json","Content-Encoding":"gzip"}), "response-encoding"),
            (FakeResponse(headers={"Content-Type":"application/json","Content-Length":str(receipt.MAX_RESPONSE+1)}), "response-size"),
            (FakeResponse(headers={"Content-Type":"application/json","Content-Length":"-1"}), "response-size"),
            (FakeResponse(headers={"Content-Type":"application/json","Content-Length":"3"}), "response-size"),
            (FakeResponse(body=b"x"*(receipt.MAX_RESPONSE+1)), "response-size"),
            (FakeResponse(body=b""), "response-size")]:
            with self.subTest(code=code):
                out, op = fetch(response)
                self.assert_blocked(out, code)
                self.assertEqual(len(op.calls), 1)

    def test_duplicate_critical_header_stops(self):
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["Content-Length"] = str(len(RESP))
        headers["Content-Length"] = "0"
        out, op = fetch(FakeResponse(headers=headers))
        self.assert_blocked(out, "transport-unavailable")
        self.assertEqual(len(op.calls), 1)

    def test_invalid_receipt_never_emits_body(self):
        out, op = fetch(timer=clock(end="2026-12-29T05:12:00Z"))
        self.assert_blocked(out, "receipt-invalid")
        self.assertEqual(len(op.calls), 1)
        out, op = fetch(FakeResponse(body=b"not-json"))
        self.assert_blocked(out, "invalid-proof")
        self.assertEqual(len(op.calls), 1)

    def test_redirect_handler_refuses_follow(self):
        self.assertIsNone(f.NoRedirect().redirect_request(None, None, 302, None, {}, "https://example.invalid/"))

    def test_cli_requires_explicit_jobs_and_prints_only_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d)/"jobs.json"
            path.write_bytes(REQ)
            captured = []
            def mock(r):
                captured.append(r)
                return fetch(jobs=r)[0]
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = f.main(["--jobs-file", str(path)], fetch=mock)
            self.assertEqual(code, 0)
            self.assertEqual(captured, [REQ])
            self.assertEqual(json.loads(buf.getvalue())["state"], "candidate-only-preview")
            self.assertEqual(sorted(p.name for p in pathlib.Path(d).iterdir()), ["jobs.json"])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = f.main(["--jobs-file", str(path/"missing")], fetch=mock)
            self.assertEqual(code, 2)
            self.assert_blocked(json.loads(buf.getvalue()), "jobs-file-unavailable")
            self.assertEqual(captured, [REQ])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            f.main([], fetch=mock)


if __name__ == "__main__":
    unittest.main()
