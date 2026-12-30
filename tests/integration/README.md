# AWS acceptance tests — Task 4.7

The suite exercises a real deployment, not mocks. **Do not run it live until Task 5.** No live results are claimed in Task 4.7.

## Offline verification (now)

From the project root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pytest --lf-report task-4-8-offline.json
.\.venv\Scripts\python.exe -m pytest tests/integration -q
```

The default test path is `tests/unit`. Expect 313 passes offline and 12 skips when explicitly collecting the integration folder without opt-in. The pytest configuration protects offline runs using synthetic AWS credentials and blocking in-process networking; this is a test guard, not an OS sandbox. `--lf-report` writes a new JSON file under ignored `evidence/raw/`. Use a new name each time.

## Task 5 prerequisites

- Complete local Task 4.8 verification and pass the Task 5 deployment preflight. Confirm Free Plan/credits, Mumbai region, approved resource names and current temporary credentials privately.
- Deploy and seed the dedicated synthetic prototype using the reviewed procedure. Run the acceptance suite before manual demos that change its required stock. Rice (`PROD-001`), Bread (`PROD-004`) and Tea (`PROD-005`) must have respectively 100, 5 and 0 available units and no reservations. Run alone, without other concurrent demo clients.
- Confirm the expected account ID privately and use the existing `lanka-fresh-terraform` credential-process profile. The suite reads only trusted Terraform output JSON (or local Terraform outputs), and validates account, region, endpoint and names with the existing operator client.
- The operator must have the existing CLI permissions (`sts:GetCallerIdentity`, `execute-api:Invoke`, `dynamodb:GetItem`, `sqs:ReceiveMessage`), plus `logs:FilterLogEvents` on the Order Management and Outbox Publisher log groups. Do not broaden Lambda roles for operator verification.
- Set `TF_VAR_expected_account_id` privately, or provide the verified 12-digit ID via `--lf-account`. Never commit the account ID or output file.

## Task 5 live command (only after prerequisites)

```powershell
$runId = "accept-" + (Get-Date -Format "yyyyMMdd-HHmmss")
.\.venv\Scripts\python.exe -m pytest tests/integration --lf-live --lf-run-id $runId --lf-profile lanka-fresh-terraform --lf-report "$runId.json" -x --tb=short
```

This uses `TF_VAR_expected_account_id` if set, or requires `--lf-account`. If using a previously exported trusted Terraform output JSON file, supply `--lf-outputs-file` with the local path. Avoid copying state/output files into the repo or evidence.

The opt-in requires a new run identity, expected account, and new report filename. Only integration tests may be selected in a live run. A complete clean-path run submits at most seven POST requests: one valid Rice order, one invalid quantity, one out-of-stock Tea request, two replays (same and conflicting payload), and two competing Bread orders. The expected effect is exactly two accepted orders (2 Rice and 3 Bread units reserved), two rejected order records, and no record from the invalid request. The suite never writes directly to DynamoDB, changes IAM, seeds stock, purges or deletes SQS messages, or deploys/destroys infrastructure. SQS receives do temporarily affect visibility.

A failed/partial run may already have persisted orders. Do not reset stock, change keys to force success, or rerun blindly. Use the client to inspect the exact original identity `accept-<runId>-normal` (other suffixes are `invalid`, `empty`, `race-a`, `race-b`). A 202 or ambiguous transport failure is not clean-path success; reconcile the original key. A fresh complete run requires a freshly deployed/seeded isolated dataset, not merely a new run ID. Do not repeat deployment or incur extra cost just to obtain a passing report.

## What the live suite proves, and what it does not

T01–T07, T09–T10 and T12–T14 are automated here. Strong reads check exact order, reservation and outbox records. T09 observes a committed matching pair; failure atomicity is tested offline, not proven by a successful read alone. T10 requires actual SQS receipt and durable `PUBLISHED`, not a mock or an outer EventBridge ID alone. T13 checks correlated markers rather than exporting full logs. T14 checks the same known route with and without signing. No unbounded retries or attempts to bypass authentication are used.

T08 and T11 have offline fault-injection coverage, but deployed failures require controlled Task 5 procedures. T15 is a post-cleanup verification and is not part of the live test process. These remain separate evidence gates:

| ID | Controlled live procedure (Task 5 only) | Evidence required |
|---|---|---|
| T08 | Review a narrowly scoped, temporary acceptance-transaction failure on the isolated prototype, leaving Inventory reservation available. Submit one new order, observe pending state, restore the original configuration, then let the existing recovery mechanism reconcile the same identity. Stop if a safe controlled failure cannot be arranged. | Confirmed reservation with `PENDING_STOCK` order and no outbox record during failure; same reservation after recovery, `PENDING_PAYMENT` and matching outbox. No second stock deduction. |
| T11 | Review a temporary publication failure on the isolated prototype (e.g. scoped publisher denial for the target bus only), then restore its original access and observe the existing scheduled recovery. Do not change event payloads or delete outbox records. | Accepted order and durable pending/leased outbox during failure; original event identity becomes `PUBLISHED` and is independently observed via SQS after restoration. |
| T15 | After capturing all evidence, use the reviewed Task 4.8 cleanup procedure against the verified account and this deployment only. | Reviewed destroy/cleanup result and confirmation of no remaining prototype resources; inspect remaining credits. |

Fault injection and rollback procedures are now documented in `docs/operational-runbook.md` and must be reviewed in Task 5 against the actual deployed IAM/resource identifiers. The reviewed-plan and cleanup commands are in `docs/deployment-guide.md`. Do not make temporary policy changes now. If live fault injection is not safe or permitted under the Free Plan, record the limitation explicitly; offline simulated recovery is not live evidence.

## Report interpretation

The JSON report contains `mode`, `runId`, Python/pytest versions, timestamps, exit code, selected test count, per-test phases and counts of passed, failed, skipped and not-run tests. `complete` means all selected cases finished (not that all passed). Use `mode=LIVE`, `complete=true`, `exitCode=0`, all 12 live cases passed, and no skipped/not-run cases for successful automated cloud acceptance. A partial selection is not full acceptance. The report deliberately excludes provider responses, logs, headers and credentials. For business evidence, use the redacted CLI captures and screenshots separately. Never share raw logs, private resource identifiers or Terraform state.
