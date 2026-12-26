# DATA-10 — read-only award-detail pilot

Official contract: https://github.com/fedspendingtransparency/usaspending-api/blob/master/usaspending_api/api_contracts/contracts/v2/awards/award_id.md
Official endpoint: https://api.usaspending.gov/docs/endpoints

The previous Award Search preview cannot identify obligations or current/potential amounts. The new isolated pure function uses exact generated award key, PIID and internal ID, checks receipt and bounded raw JSON, returns source field names separately, and never attributes a ticker, makes a transaction claim, or writes data. Both agency codes must identify National Archives and Records Administration; pilot allows only office supplies and medical/safety supplies PSC. It does not ingest descriptions or other source metadata outside its limited financial projection.

Actual read-only HTTP 200 GET, direct matching HTTPS URL without redirect, 2026-12-26T16:50:18.077972+00:00:
https://api.usaspending.gov/api/v2/awards/CONT_AWD_88310320F00215_8800_88310320A00019_8800/

Raw SHA256: b62347e11d14595c4c29c3109261b3fd086ef37ffd9abcc2b5fc91a719524275
Contract PIID 88310320F00215; internal ID 125550132; contract type A (BPA call); NARA, civilian COVID safety items. Signed date 2020-08-17; publication date not established.
USD base_exercised_options 4601.96; base_and_all_options 4601.97; total_obligation 4601.96; total_outlay 4601.97. Cross-check public award page: https://www.usaspending.gov/award/CONT_AWD_88310320F00215_8800_88310320A00019_8800
Actual raw bytes passed parser. Raw body not committed; hash records retrieval; future source revisions can change hash. No inference of payment or incremental obligation; no proof of issuer identity, source completeness, live delivery, or DB integration.

Nine offline unit tests passed, including negative and zero values, null, source/identity mismatch, out-of-scope refusal, future receipt, wrong contract type, malformed amounts and duplicate JSON key. Run from repo root: python -m unittest discover -s tests -p test_usaspending_award_detail.py. No workflow, scheduler, writer or prior adapter changed. DATA-10 remains partial.
