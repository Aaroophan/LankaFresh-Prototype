# Verification evidence

Task 4.1 contains no AWS deployment evidence.

Later, keep reviewed screenshots and test-result summaries here. Record successful Terraform deployment, API responses, stock records, accepted orders, outbox records, SQS event receipt, recovery tests and cleanup.

Redact account identifiers, personal information, session details and other sensitive metadata from any evidence intended for submission. Never capture or distribute credentials, access keys, session tokens or Terraform state. Store unreviewed local material under `evidence/raw/`, which is excluded from Git.

## Task 4.6 CLI evidence

The client can save a new structured JSON file with `--evidence NAME.json` under `evidence/raw/`. It never overwrites an existing file; preview evidence is explicitly labelled PREVIEW, and is not cloud deployment evidence. Live results can contain synthetic business identifiers, event IDs and internal database records. Review and redact before sharing. Do not capture AWS credentials, full Terraform output/state, signed HTTP headers, queue URLs or SQS receipt handles in submitted material. See `docs/testing-client.md`.


## Task 4.7 pytest evidence

Use `python -m pytest --lf-report <new-name>.json` for offline results. The report is metadata-only (test identities, phase outcomes, durations and counts, versions, timestamps and exit code), under ignored `evidence/raw/`. Integration tests skip without live opt-in. A report that has `complete=true` may contain failed or skipped tests; verify mode, selected cases, exit code and counts. Task 5 requires separate real deployment, event and controlled failure/cleanup evidence. See `tests/integration/README.md`; do not expose account IDs, provider errors, credentials, signed headers or raw logs.

## Task 4.8 deployment and cleanup evidence

Keep private plan files and fingerprints under `evidence/raw/deployment/`.
They can contain account IDs, Terraform configuration and other sensitive
values. Never submit them, state, raw IAM JSON, signed request headers,
unredacted AWS screenshots, raw logs or credentials. The source archive
contains no raw evidence.

Record these gates in a reviewed submission evidence index (PASS, FAIL,
NOT RUN or BLOCKED), with actual timestamp and evidence filename:

| Gate | Evidence |
|---|---|
| Local implementation | Task 4.8 OFFLINE report, package verification, Terraform validate |
| Cost/account | Redacted Free Plan/credits and region screenshot, sanitized preflight summary |
| Deployment | Reviewed creation summary and sanitized apply-complete/verified reports |
| Seed | Five initial synthetic records, first seed result |
| T01–T07/T09–T10/T12–T14 | LIVE 12-case report; actual order/stock/outbox/SQS and correlated log screenshots |
| T08 | Original key, blocked pending intent/reservation/no event, restored role and recovered same identity |
| T11 | Original event and failed publication state, restored role, PUBLISHED and actual matching SQS receipt |
| Recording | Demonstration evidence showing order, reservation and event publication |
| T15 | Reviewed destroy summary, cleanup-verified report, scoped console absence and post-cleanup credits |

The runner's sanitized `checks.json`, `verified.json`, `apply-complete.json`
and `cleanup-verified.json` are produced only when the corresponding commands
succeed. Review them before sharing. Do not fabricate these files during
Task 4.8. A failed or incomplete operation may have created resources and
must be recorded separately, not represented as a successful report.
