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


## 28 December — explicit recipient linkage and display preview (disabled)

This extends the existing pilot without changing initial receipt or original source numbers. The parser now preserves explicit civilian scope (both NARA agency codes, allowed PSC, prime recipient only) and the source performance period fields, including source's legacy midnight date representation and separate modification date. Unreported period stays null. No performance-period timestamp or publication inferred.

Actual direct HTTPS GET of the exact same public NARA award at 2026-12-28T19:30:22.303685+00:00, HTTP 200, no redirect. Same raw SHA-256 as 26 Dec: `b62347e11d14595c4c29c3109261b3fd086ef37ffd9abcc2b5fc91a719524275`. Candidate exact parser and new preview function passed real raw bytes. Start 2020-08-17, end 2025-09-28, potential end 2025-10-02 (source preserved "2025-10-02 00:00:00"), modification date 2025-09-02, four source amounts unchanged. Official [award page](https://www.usaspending.gov/award/CONT_AWD_88310320F00215_8800_88310320A00019_8800) independently shows the same period, amounts and recipient UEI. No explicit independently verified CIK/ticker connection was found for this recipient; current and historical ticker remain unknown. Do not infer any ticker from recipient/parent name, parent UEI, awards shared by a subsidiary, or industry.

New pure `preview_link(raw, endpoint=..., expected_award_id=..., received_at=..., now=...)` calls the exact original pilot parser and returns a safe unlinked award preview plus a terminal-shaped `contract_preview`. Optional linking is gated on ALL of:
* authorized independent evidence attestation `link` with kind `explicit_uei_cik_same_legal_entity`, verified true, relationship `prime_award_recipient_is_issuer_legal_entity`, exact reported recipient UEI, award key/hash/signature date, exact SEC issuer CIK, SEC filing URL under its CIK/accession, actual receipt, raw SHA; supplied `identity_raw` must match hash and include both explicit identifier tokens. Token presence alone is NEVER the legal entity determination. A reviewer must establish direct same-entity evidence and the explicit identity continuity period covering signed date through current listing receipt, not just a name or parent/subsidiary association.
* independently supplied `listing_raw` actual SEC Submissions JSON for that exact CIK (canonical URL), with `listing` receipt/digest and explicit intended ticker. Require one unique supported US exchange listing, no selecting among multiple class tickers or parent securities. The resulting ticker is explicitly scoped to the current SEC listing receipt, not the ticker as of historical signature. No such real corroborating pair was supplied in this pilot.

If no proof is supplied, recipient remains unlinked with blank terminal ticker; if a partial/mismatched proof is supplied, fail closed without a linked result. Scope and proof digest checks validate input and joins, not external source authentication or the legal determination. Publication remains unknown; signed date is event date only, retrieval and receipt separate. Four reported amounts are retained with distinct labels, no incremental obligation/payment assertion. Even independently linked issuer evidence does NOT mark the contract fact fully verified: `verified:false`, no criticality or signal; full proof retained in nested attribution, write_authorized=false. 

Terminal main 570a3fd `coEventFeed("contracts")` reads existing private contracts collection and renders `t/title/at/stage/agency/amount/detail/src/url`, passport event/publication/retrieval, exact ticker filtering. In-memory replay using the actual public NARA candidate with exact terminal functions accepted 1/1 unlinked row, no clock conflict, no ticker match, publication unknown. It does not write to that collection, expand its permissions or enable a source. No global coverage claim, no production integration, no readiness promotion.

Existing 9/9 detail tests plus 8/8 linkage/period tests in isolated Python. Reproduce `python -m unittest discover -s tests -p 'test_usaspending_*.py'`. Positive CIK linkage test inputs are hypothetical, synthetic contract evidence only; no actual issuer link established. 
