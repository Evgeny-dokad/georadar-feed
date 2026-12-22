# DATA-16 — continuation of chatgpt/DATA-16-reserve (candidate only)

Base: georadar-feed d48f1b0 (owner-supplied existing 0dbb680, ccf1e13, d48f1b0 retained). No main, production, portfolio, agent or credential changes.

## Local scope and tests
- Preflight reserve requests before queue; recheck API, age, session and recent valid publication inside same quotes-loop lock. queue:max prevents eviction of pending primary. Obsolete reserve expires at 30 min. Primary preserves existing cron and waits until next period if prior publication fresh. Read/API failure fail-closed. Tests simulate TOCTOU; actual GitHub queue still needs controlled verification.
- Shared publisher: re-read whole existing tree each attempt; no unsafe force fallback; strict force-with-lease, bounded retries, validate release count/digest, generation coherence, status, chronological monotonicity, previous coverage and historical keys/dates. Failed collection/publish status never replaces last valid latest.json. Concurrent map/quote tests use local bare Git and simultaneous pushes; retry preserves both files and history.
- Producer: exact trading bar date, per-batch received_at, generated_at completion, started_at distinct; delayed data not live. Regular-session threshold 3000 current bars and 80% eligible universe; incomplete input preserves last good publication. History load failure doesn't replace history. Failed iteration cannot reuse older local output.
- Existing Drive delivery preparation: overwrite-only existing files, verified copied snapshot of successfully committed feed, status final marker, no creation/accounts/credentials. Disabled absent explicit DRIVE_DELIVERY_ENABLED=true; see DATA-16-DRIVE.md. Real IDs/secret scope and single writer not confirmed.
- Offline CI synthetic standard-library tests, no market collection or Drive live calls. Existing quotes and map cron strings unchanged.
- Local verification: 40 unittest cases passed. GitHub-hosted CI, actual provider and Drive delivery not claimed.

## Integration gates and rollback
1. Review exact branch diff and CI; PR only, merge only after owner approval. Confirm GitHub queue:max support and two-stage suppression on isolated contour. Dispatch reserve=true: fresh feed, active/queued primary, old request, race and failed API must not start collection. Primary scheduled collection continues.
2. Validate quote/map race and prior feed read failure locally before production. Preserve latest/status/history/map; no deliberate disruption of working feed.
3. Before enabling Drive verify existing latest/status file IDs, prior schema, repo secret scope and exclusive writer. No create, ACL expansion or secrets in reports. Prove GitHub→Drive→terminal matching release and source time.
4. Only after tests and owner-approved merge configure free cron-job.org: POST existing quotes-feed workflow dispatch endpoint, {"ref":"main","inputs":{"reserve":true}}, NY timezone weekdays 09:20/12:20/15:20; existing GitHub cron remains. Fine-grained PAT only georadar-feed Actions read/write, limited expiry; repo-wide Actions permission technically not workflow-only. Owner must understand actual scope; secure credential entry, never paste into reports. Verify duplicate dispatch, legitimate reserve, absence of lost map/history, chain end-to-end. No activation by these changes.
5. Rollback: disable external scheduler and optional Drive flag first; revert reviewed PR in isolated branch after authorization, not force-push or production DB changes. Preserve last valid feed.
6. MASTER PLAN v1.2: DATA-16 remains partial until actual gates. CC-11/NTF-06 client branch independent and requires approval. No percentages changed.
