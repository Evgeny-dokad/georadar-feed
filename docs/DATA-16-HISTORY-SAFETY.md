# DATA-16: history date integrity and reversible rollout

Observed public legacy history arrays are not sufficient evidence of positional date alignment. In particular, a missing symbol/day could shift a later value, and prior code could store a previous-session bar under a later release date.

## Guard A
- Stop all history mutations, including attempted legacy and verified namespace overwrites. Latest/status and map publication remain independent and use the existing lease/CAS.
- Reject a newer release if a previously dated symbol would move to an earlier or unproven source day. Preserve the prior atomic latest/status/history/map; failure is surfaced rather than falsely fresh data.
- Report unpriced eligible symbols as missing; mark incomplete coverage degraded, without fabricating quotes.
- Do not emit relative volume derived from legacy history. The terminal must only calculate RVOL when it has evidence for preceding aligned sessions.
- Existing legacy and any future verified data are retained exactly, no backfill/repair inferred from position or release dates.

## Verified writer B (separate dependent change)
- Preserve the existing legacy top-level snapshot. Append only aligned source-day observations under a separate `verified` object; NULL for missing observations, no fabricated close/zero. Dates are daily bar dates, not trade timestamps, and the name indicates validated alignment, not exchange-certified closing prices.
- Publisher verifies source-day identity, date, actual observed values, coverage, monotonic retention, immutable overlapping dates, and no namespace downgrade within the existing lease/CAS. Do not use legacy values as reliable history. Retention for the verified window is 30 observed dates.
- Before either merge, verify no active or queued collection on older SHAs, current HEAD, free offline tests and Gitleaks. Do not cancel or launch duplicate jobs. On the first actual A release, check that legacy history and map remain unchanged; only then merge B when no A/older jobs can conflict. Do not activate external reserve until separate DATA-16 acceptance.
- Safe rollback of B: revert only B to guard A, which neither writes history nor accepts modified history inputs; retain all already published verified and legacy data. Never reset the public feed branch or revert to pre-A collector after B. Reverting A before B (if necessary) requires review of legacy-date risk; the prior writer is known to be unsafe for history. Keep A as fallback.
- Do not claim a full historical backfill, intraday RVOL or working delivery/acceptance from synthetic tests. Collector scheduling, map workflow, Drive ACL, credentials and agent configuration are not changed.
