# DATA-09 — explicit OpenFIGI receipt fetch (disabled)

Additive operator-only CLI companion to
[the mapping receipt preview](DATA09_OPENFIGI_RECEIPT_PREVIEW.md).
The source is the documented [OpenFIGI v3 Mapping API](https://www.openfigi.com/api/documentation).
A mapping request is a read-only lookup. No account, key, cron, feeder
workflow, database access, writer, registry consumer or watchlist
discovery has been added.

An operator may explicitly invoke it from the repository root using a
file containing chosen, authorized public mapping jobs. For example,
the archived generic sample in
`tests/fixtures/openfigi_generic_20261229/request.json` shows the
only supported schema (one distinct ticker per job, at most 10 jobs,
exact MIC, USD, Equity/Common Stock). The command is an example for
future explicitly requested acquisition, not a command run during
this work:

```sh
python -m collectors.openfigi --jobs-file tests/fixtures/openfigi_generic_20261229/request.json
```

Specify `--jobs-file -` to provide explicit stdin. There is no default
job list or automatic fetch on import. Do not put private holdings or
watchlists into repository fixtures. The returned stdout can contain
the explicitly queried scope and raw response, so keep any nonpublic
scope local and authorized.

The transport performs **one** bounded standard-library HTTPS POST
to the exact v3 mapping endpoint; timeout 15 seconds, no redirects,
retry or rate-limit loop. Request validation precedes I/O, and the
response must be HTTP 200 at the exact URL, JSON MIME, uncompressed,
and at most 250,000 bytes. Duplicate critical headers, invalid or
conflicting length, incomplete reads, HTTP/rate-limit errors and
invalid receipt proof stop without emitting raw response material.
Both clocks and exact SHA-256 digests are acquired locally. Successful
stdout is one JSON envelope with exact original bytes encoded as
base64 and the unchanged point-in-time candidate-only parser output.
Nothing is written to the database or repository. Mapping API
responses lack explicit alias validity intervals; they cannot be
used to admit a temporal registry record, infer CIK or claim a
verified quote identity.

Offline test uses a mocked transport that replays the **already
acquired** exact generic HTTP 200 response bytes and receipt from
PR36. It verifies the one exact request, no retries or credentials,
fail-closed transport, preserved receipt/digests, explicit CLI input
and result semantics. No new live request was made.

```sh
python -m unittest discover -s tests -p 'test_openfigi*.py' -v
```

DATA-09 remains partial; this is an opt-in transport for candidate
evidence, not historical alias/working-registry acceptance.
