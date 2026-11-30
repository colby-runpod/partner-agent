# Team Partner Agent posting service

Status: PR preparation, November 30, 2026. **Not deployed. Production approval required.**

This supersedes the legacy intake behavior in STABILIZATION_RELEASE.md and INTAKE_ALIGNMENT.md for the Team Partner Agent only. It implements Colby's review decisions on the November 29 document, including his explicit choice of a fixed eight-channel allowlist. It does not change the Notion guide or Partner Ops behavior.

## Ownership

- Claude owns capture, scoring, routing, all intake writes, summary content, Activity Log/ledger writes, pickup decisions and reconciliation. Colby makes invitation decisions in Notion.
- The agent reads Queued Outbox rows, posts their supplied content and records transport receipts/errors on those same rows. It never creates Notion rows.
- No Slack listeners, reactions, interactive buttons, Q&A, agent summaries, guide loading or policy gates exist in the posting image. Legacy Python libraries remain in the repository for the separately packaged Partner Ops service and historical regression tests; they are excluded from the Team Partner Agent image and have no path from its entrypoint.
- Claude can queue daily digests and weekly updates; the poster handles those like any other approved message. Invitation: rows are plain notifications with no buttons or decision writes.

## Transport contract

Poll every 60 seconds. Select Status=Queued, title starting pipeline:, Invitation: or weekly-update, excluding TEST anywhere (case-insensitive). Honor Not Before. Process by Post ID ascending, without age or score gates. Children whose parent has not reached Posted wait without an error; a parent must have a valid receipt in the same channel.

Fixed destinations: C0C7R970C5T, C0CAL8C08RK, C0CAKA6PW8K, C0CCQ9311D2, C0CCBS9NU2V, C0CD3M1QG4U, C0C7HG8KYFL, C0CARSDJ4H0. New destinations require a reviewed code change. Guide edits cannot affect posting because the runtime never reads the guide.

Payload: optional explicit Mention IDs line, unchanged Body, then `_ref OUT-n_`. No inferred mentions, link normalization, added cc, buttons, automatic splitting or rewritten summaries. Empty mentions remain empty. More than one Slack link on a line is preserved.

Malformed Markdown links, HTTP links, visibly truncated URLs, invalid mentions/thread IDs and bodies exceeding the conservative 30,000-character total-message limit fail individually. Claude must correct the source and decide whether a new row is needed. Rejecting long messages prevents hidden truncation or multiple unreceipted continuation sends. Channel errors use `channel_not_allowed`. Other mechanical errors use `empty_body`, `markdown_link`, `http_link`, `truncated_url`, `bad_mention_ids`, `bad_thread_ts`, `bad_post_id`, `bad_not_before`, `body_too_long`, or `parent_channel_mismatch`.

Only outbox Status, Error, Message TS, Permalink and Posted At can be written. Successful posting clears the old guide-validation error. Confirmed By/At, Decision, intake, Activity Log, Candidate Reviews and Automation Ledger are never written by this service.

## Duplicate safety and retries

- One PostgreSQL advisory-lock owner across all revisions; no reconnect after losing the owning connection. SQLite file locks are for local tests only.
- Durable per-row send fences and receipts in a separate transport table survive process restarts. Migration imports old Slack receipts and unresolved sends without deleting legacy data.
- Before a new send, fully paginate the destination's seven-day bot history (or the specified thread, including old parents) for an exact `_ref OUT-n_` footer. OUT-1 does not match OUT-10. Incomplete history never authorizes a send.
- A durable receipt or existing Message TS prevents a new send. A successfully recovered Slack post gets its original receipt, not a replacement message.
- A send timeout/5xx may mean Slack accepted the message. If history cannot find it, keep the row Queued with an uncertain-send error for reconciliation. A negative search is not sufficient proof to resend. This deliberately favors avoiding duplicates over blind retry.
- Definite rate limits and read/receipt errors use durable backoff: 1, 2, 5, 10, then 30 minutes, honoring longer Retry-After values. Permanent errors fail only the affected row. Failed and Cancelled rows are never reset.
- Recheck Queued state before send and before receipt write. A cancellation during send is not overwritten; the transport receipt remains durable for reconciliation. Notion has no atomic compare-and-swap here: producers must not edit or cancel an in-flight row to recall a Slack send.
- This deduplicates an Outbox row, not separate rows representing the same lead. Claude owns source-event identity and cross-row deduplication. Imported legacy receipts cover older posts without a ref footer. Audit unreceipted legacy rows before first activation.

## Health and operational alerts

Keep /healthz and /readyz; every POST returns 410, including old Slack event/action routes. Readiness exposes API errors, stale poster progress and a stall when due Queued work is older than two hours and no delivery progress occurred for four hours. Last progress is persisted across restarts. Existing AWS probe/SNS sends failure and recovery email notifications. No self-generated Slack alerts or recaps are posted. Claude reports individual held/failed rows in its digest.

## Deployment plan (not executed)

1. Obtain Colby's explicit production approval. Confirm manual pipeline catch-up and inspect the current backlog and receipts; the November 19 snapshot is not proof of today's state.
2. Keep the shared Notion integration unchanged. Colby approved reusing the IT-approved shared integration on November 30. Keep NOTION_TOKEN wired to team-partner-agent/pilot/notion-token; do not change integration permissions or rotate the shared token. The Outbox/receipt-only boundary is enforced by code, not by integration permissions. Use only the bot token and restricted database credentials required for transport. No Anthropic/Gmail/guide secrets in this container.
3. Review Slack permissions separately with Colby: chat:write and history for public/private allowlisted destinations, including thread-history access. Disable old events/interactivity only with approval. The new service already has no handlers.
4. Stop and verify all legacy poster/review tasks. Check pending sends and existing receipts before release. Never overlap the old poster (different lock) with the new one.
5. Apply migrations/004_posting_delivery.sql with the migration identity, after the old writer stops. It preserves data and imports its receipts/uncertain-send fences. New runtime uses existing restricted agent_runtime credentials over verified TLS.
6. Build the default Dockerfile at the reviewed commit and push an immutable digest. Use POSTING_STORAGE=postgres, DB_HOST, RUNTIME_CREDENTIAL, DB_SSL_ROOT_CERT, SLACK_BOT_TOKEN, NOTION_TOKEN, SLACK_TEAM_ID and AGENT_RUNTIME_MODE=active. Replace the revision-36 command override with `["python","service.py"]`; do not preserve its legacy embedded launcher. Keep one instance.
7. Legacy scripts/deploy_aws_active.py now deliberately refuses deployment, so a merge/manual click cannot silently run the obsolete launcher. Prepare and review the new deployment request after approval.
8. Verify live acceptance below using approved, explicitly identified fixtures; do not label them TEST because TEST rows are intentionally excluded. No live tests were run in this PR preparation.
9. After production verification, update the Notion agent entry and coordinate the guide/Claude task changes. Do not tick Agent Updated before first-natural-lead verification.

Rollback: stop the new poster first; reconcile its send fences and persist all recovered receipts to Outbox before restoring the previous immutable image/config. Restore only the frozen revision-36 configuration, never re-enable legacy reviews implicitly. Do not replay uncertain rows. Retain the new transport table for investigation; no down migration or data deletion.

## Acceptance evidence

Automated tests cover all eight channels, isolated validation failures, rate limits, parent plus three replies, exact receipts, multi-link bodies, no guide dependency, no intake/business writes, retired callbacks, send/receipt crashes, destination changes, cancellation, pagination and single-worker locking.

| November 29 acceptance | PR evidence | Production |
| --- | --- | --- |
| 1 Guide edits do not stop posting | No runtime guide imports; fixture test | Pending approval |
| 2 Disallowed channel fails alone | Unit test; following row posts | Pending |
| 3 Transient errors | Rate-limit retry; ambiguous send/receipt fencing | Pending |
| 4 Parent + three replies | Unit test with per-row receipts and no added mentions | Pending |
| 5 Pickup changes | Intentionally delegated to Claude; no reaction handler/writes | Pipeline verification pending |
| 6 No intake rows/review cards | Separate image, receipt-only API boundary, callbacks 410 | Pending |
| 7 Stall alert/recovery | Readiness tests; existing AWS email path retained; no Slack alert | Pending |
| 8 OUT-375..427 recovery | Synthetic old-row ordering/receipt tests only | No backlog posts authorized or executed |

Remaining release requirements: approved existing credentials, reviewed migration/cutover request, live history permissions, live crash/restart acceptance, actual backlog receipt audit and first natural lead verification. Unit tests are not a production delivery claim.

Local validation on November 30: 582 Python tests pass, including 24 posting-service tests; git diff --check passes. Native and linux/amd64 container builds pass; image isolation and credential-free AMD64 standby health checks pass. Existing Notion token reads the Outbox schema/queue; Slack bot identity and history/thread reads pass for all eight destinations. Queue snapshot: 76 Queued, 74 eligible; all 74 pass mechanical validation. No write-permission probe or production posting test was performed. Read-only AWS diagnostic on revision 36 passed verified database TLS: 118 posted and 3 settled legacy delivery records, no sending/sync/deciding rows. New posting_delivery table is absent as expected; migration remains an approved-cutover step. All 582 tests reran successfully. Recheck receipts after stopping the old writer at cutover; this preflight is not an exactly-once production guarantee. No production changes or Slack posts were made.
