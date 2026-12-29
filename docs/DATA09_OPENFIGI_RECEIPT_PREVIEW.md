# DATA-09 — generic OpenFIGI receipt preview (disabled)

Official source [OpenFIGI v3 mapping documentation](https://www.openfigi.com/api/documentation) and
[OpenAPI](https://www.openfigi.com/api/openapi-spec), point-in-time mapping only.
The unauthenticated mapping API is free, limited to 10 jobs per request,
25 requests/minute. No account, API key or recurring fetch is added.

On 2026-12-29 at 05:13:23.093677 UTC, one two-job public generic sample
was requested from `POST https://api.openfigi.com/v3/mapping`. The
recorded HTTP 200 response receipt was 05:13:27.800796 UTC.
The request and response bytes in
`tests/fixtures/openfigi_generic_20261229/` are the exact acquired
bytes, with SHA-256 pins in `meta.json`. No holdings/positions, private
watchlist, credential, external account or quote request was sent.
The KO/XNYS/USD Common Stock query returned one distinct FIGI,
composite FIGI and share-class FIGI. The AAPL/XNAS/USD job returned
"No identifier found"; no alternate MIC, alias, or match is inferred.
Both jobs explicitly constrain MIC, currency, sector and security type.

`collectors/openfigi_receipt.py` has no I/O: caller supplies exact
request/response bytes, exact URL, HTTP 200, request and receipt clocks,
and both SHA-256 pins. The parser is bounded, duplicate-key rejecting,
requires one unique ticker per job/batch, exact requested ticker and
equity/Common Stock types, unique single result, syntactically valid
FIGI check digits and distinct identifier levels. It rejects/withholds
duplicates, ambiguity, mismatch and missing evidence. The response
returns exchange code (not MIC/currency), so `requested_mic` and
`requested_currency` are preserved as **query constraints**, not as
independently echoed values. A caller-receipt mode is a trust boundary:
the parser cannot authenticate network acquisition by hashing bytes.
The synthetic mode marks output explicitly. The archived sample is
replayed with its historical receipt cutoff, not the current clock.

The output is only a non-writing point-in-time mapping candidate, not
a temporal registry record, independent issuer attestation, or a quote
verification. It does not derive CIK, venue aliases, `instrument_id`,
source document publication time, or `valid_from`/`valid_to`.
The official mapping result does not give its historical validity interval.
Existing DATA-09 `instrument_registry_assembly` requires separately
verified finite validity and an exact same-day SEC/Yahoo association.
Its admission gate remains unchanged and a test proves that an
OpenFIGI-only candidate cannot enter the temporal registry. This
advances independent source evidence only; DATA-09 is not yet accepted.
No workflow, database, agent, registry or terminal consumer is activated.

Offline regression: `python -m unittest discover -s tests -p 'test_openfigi_receipt.py' -v`.
