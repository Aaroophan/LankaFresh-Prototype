# Operational runbook — Task 5 only

This runbook is deliberately a human-reviewed procedure, not an automatic
fault injector or general-purpose cloud cleanup script. Use only the isolated
synthetic prototype and verified Free Plan account. No policy changes, orders,
AWS plans or deployment actions are part of Task 4.8.

## Stop / recover matrix

| Symptom | Action and evidence |
|---|---|
| Expired login / credential process | Refresh the existing login; re-verify STS account before proceeding. Do not create access keys. |
| Wrong account, region, override or resource-name collision | Stop before creation; correct local configuration only. Never import an unrelated object. |
| Terraform provider/format/ZIP check fails | Fix offline, rebuild, verify, and create a fresh plan if any planned input changes. |
| Free Plan restriction or IAM/PassRole denial | Record the precise action and sanitized error category. No upgrade, broad permission, or policy circumvention. If partially provisioned, review cleanup. |
| Apply interrupted / failed | State may contain a partial deployment. Retain original state and backup; inspect locally with `terraform -chdir=infrastructure state list`, then review an exact scoped destroy plan for tracked resources. Do not rerun the original plan. If a name exists outside state, verify ownership and consult the operator before manual cleanup. |
| 202 / timeout / 503 | GET and inspect by original key; a timeout is not a failed reservation. Reconcile by repeating the same validated request only when needed. Do not change quantity or use a new key to retry. |
| 409 | Distinguish durable insufficient-stock rejection from changed-payload idempotency conflict. No second stock deduction or event. |
| PUBLISHING with no acknowledgement | Wait for the 120-second lease to expire and the next five-minute recovery pass. Verify original domain event ID, not EventBridge's outer ID. |
| PUBLISHED but no SQS receipt | Inspect event rule, queue policy and target DLQ; bounded polling may miss a temporarily invisible message. Publication is not delivery. Don't delete or purge messages; don't overwrite the durable event. |
| 403 unsigned | Expected for T14. A signed positive control must work. |
| Verification config mismatch | Inspect locally (eventual consistency, permission or actual drift); preserve failure evidence. Don't mark verified solely because state exists. |
| Destroy interrupted / nonempty state | Keep the state and private plan. Verify exact remaining resources; create a fresh reviewed destroy plan for the tracked subset. No state removal or account-wide deletion. |
| Cleanup read denied / orphan found | Record not verified. Check relevant console and exact named/ID resource; don't assume absence. Only authorized reviewed exact-resource cleanup. |

## T08: interrupted acceptance after stock reservation

Goal: observe the live state `PENDING_STOCK`, a confirmed inventory
reservation and **no** outbox event while acceptance is blocked; then restore
the original access and see the same reservation and eventual accepted order.
The offline test already covers failure and replay, but cannot be represented
as live proof.

Prerequisites: deployment and clean-path live acceptance passed; no other
demo writers, enough spare Sugar stock (PROD-002); verified account and
actual exact role/outbox name from Task 5. Review the current role policy in
the console. Only an authorized operator may temporarily add an isolated
**explicit Deny** statement to the Order Management role, on
`dynamodb:PutItem` for the exact outbox table ARN. Its acceptance transaction
uses the underlying item-level actions; the Inventory role is unaffected.
Do not change existing `context-access`, trust policy or permissions. Do not
change any policy outside the dedicated prototype. IAM propagation is eventual;
if a failure cannot be demonstrated safely, restore and mark live T08 not run.

Example operator variables (PowerShell, after verifying actual deployed names):

```powershell
$role = 'lanka-fresh-prototype-order-management-exec'
$action = 'dynamodb:PutItem'
$resource = "arn:aws:dynamodb:ap-south-1:$($env:TF_VAR_expected_account_id):table/lanka-fresh-prototype-order-outbox"
$testKey = 'fault-t08-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$product = 'PROD-002'
```

Follow the temporary-policy procedure below. While the deny is installed,
submit exactly one order requesting one unit, retaining the original key and
capturing the CLI evidence. Confirm (through `inspect-order`,
`inspect-inventory` and `inspect-outbox`) durable pending intent, stable
reservation, decreased available/increased reserved counter with on-hand
unchanged, and missing outbox record. HTTP 202 is expected if the handler
finishes within API Gateway's deadline; a timeout can be ambiguous. **Do not
repeat the POST just to induce the failure.** If acceptance completed before
the deny became effective, that attempt is not T08 proof.

Immediately restore by removing only the temporary policy. Within a bounded
observation window of 12 minutes, check original order/reservation/outbox
about once per minute (or invoke the same key once after restoration if
Scheduler recovery needs explicit client reconciliation; label the trigger
truthfully). Record `PENDING_PAYMENT`, original reservation, no second stock
deduction, and the one `OrderPlaced` identity; optionally verify actual SQS
delivery. Mark T08 passed live only if both the failure state and recovery
state were observed.

## T11: interrupted publication

Goal: the API accepts a live order and persists the original event while
publication is blocked; scheduled recovery publishes that same event after
restoration. Use spare Milk stock (PROD-003) and one new key, no competing
writers. The temporary explicit Deny is only `events:PutEvents` on the exact
custom bus ARN, on the Outbox Publisher role. `DescribeEventBus` remains
allowed; Order Management and Inventory remain unaffected.

```powershell
$role = 'lanka-fresh-prototype-outbox-publisher-exec'
$action = 'events:PutEvents'
$resource = "arn:aws:events:ap-south-1:$($env:TF_VAR_expected_account_id):event-bus/lanka-fresh-prototype-events"
$testKey = 'fault-t11-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$product = 'PROD-003'
```

Follow the procedure below. Observe order `PENDING_PAYMENT`, durable outbox
`PENDING` or `PUBLISHING` and absence of a confirmed publication for that
identity. An explicit AWS API denial may leave the claim leased; it is not
necessarily an EventBridge entry-level rejection. Do not claim failure if the
event published before the deny took effect.

Immediately remove only the temporary policy. Within 12 minutes (lease plus
scheduled recovery and a bounded allowance), inspect the original event until
`PUBLISHED`, and independently verify the matching SQS message using
`verify-event`. Duplicates can occur; the stored domain event ID must be
unchanged. Record attempt count and publication timestamp. If timeout or
denial persists, capture state and stop; do not loop indefinitely or
manually mark `PUBLISHED`.

## Temporary-policy procedure (review each time; not an automatic script)

Before either test, the operator must confirm the exact role/ARN and region
from the deployment and verify the current account again. In PowerShell:

```powershell
$actual = aws sts get-caller-identity --profile lanka-fresh-terraform --query Account --output text
if ($LASTEXITCODE -ne 0 -or $actual.Trim() -ne $env:TF_VAR_expected_account_id) { throw 'Account mismatch' }
$policyName = 'lf-task5-temporary-deny'
aws iam list-role-policies --profile lanka-fresh-terraform --role-name $role
```

Stop if the command fails, the temporary name already exists, the baseline
role/policies differ, or the account is not verified. Do not overwrite an
existing policy. Check the operator can remove the same policy before adding
it; if authorization is uncertain, skip the live fault demonstration. Use
the exact role/action/resource variables from **one** scenario above.
Record a private local baseline screenshot or `get-role-policy` output and
keep the existing policies unchanged. Make an ASCII JSON file in the ignored
evidence directory:

```powershell
$policyFile = Join-Path (Resolve-Path 'evidence\raw') "$testKey-deny.json"
if (Test-Path $policyFile) { throw 'Choose a new fault identity' }
$deny = @{ Version = '2012-10-17'; Statement = @(@{
    Effect = 'Deny'; Action = $action; Resource = $resource
}) }
$deny | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $policyFile -Encoding ascii
Get-Content $policyFile
```

Review that it is **only** one scoped deny, no permissions granted. Run the
following reviewed block once; never leave the temporary deny in place while
unattended. The explicit `finally` attempts rollback even on a failure;
it cannot protect against power loss or process termination. Keep a separate
operator terminal available for immediate rollback. Use a time-box of two
minutes for inspecting during failure, then press Enter to restore promptly.

```powershell
try {
    aws iam put-role-policy --profile lanka-fresh-terraform --role-name $role --policy-name $policyName --policy-document "file://$policyFile"
    if ($LASTEXITCODE -ne 0) { throw 'Temporary policy write failed or uncertain' }
    # Allow IAM propagation; there is no guaranteed fixed propagation time.
    Read-Host 'Confirm policy is visible; press Enter for the ONE fault order'
    .\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-post.json" place-order --product-id $product --quantity 1 --idempotency-key $testKey
    # Capture the pending/failure state before the deny is removed.
    .\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-order-before.json" inspect-order --idempotency-key $testKey
    .\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-stock-before.json" inspect-inventory --product-id $product --idempotency-key $testKey
    .\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-outbox-before.json" inspect-outbox --idempotency-key $testKey
} finally {
    aws iam delete-role-policy --profile lanka-fresh-terraform --role-name $role --policy-name $policyName
    if ($LASTEXITCODE -ne 0) { Write-Warning 'ROLLBACK NOT CONFIRMED: verify/remove the exact temporary policy immediately.' }
}
aws iam list-role-policies --profile lanka-fresh-terraform --role-name $role
```

Do not treat the final list command as automatic success: confirm only the
original `context-access` remains and compare its contents/trust to baseline.
If rollback was denied, stop workload and restore via the authorized operator;
do not broaden permissions or proceed to cleanup blindly. If a write was
ambiguous, inspect whether the policy exists; remove only the temporary named
policy after verifying ownership. A temporary policy is not Terraform-managed,
so forgetting it can block IAM role deletion.

Capture post-restoration evidence with new filenames:

```powershell
.\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-order-after.json" inspect-order --idempotency-key $testKey
.\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-stock-after.json" inspect-inventory --product-id $product --idempotency-key $testKey
.\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-outbox-after.json" inspect-outbox --idempotency-key $testKey
.\.venv\Scripts\python.exe scripts/prototype_client.py --live --evidence "$testKey-event-after.json" verify-event --idempotency-key $testKey --polls 6
```

These are snapshots after the required state is observed; don't repeatedly
write the same evidence filename. Before starting a test capture the actual
initial stock counts separately; the filename `stock-before` above means
during the blocked order, not initial stock. IAM changes and fault results
remain manual evidence gates. See
[AWS IAM eventual consistency](https://docs.aws.amazon.com/IAM/latest/UserGuide/troubleshoot.html)
and the relevant service IAM permission documentation. The scenario may be
blocked by project policy; that is a limitation, not a reason to bypass it.

## T15: cleanup and operational closure

Follow Section 8 of `deployment-guide.md`. Capture a reviewed destroy summary,
Terraform state resource count zero, `cleanup-verified.json`, relevant
resource console screenshots showing no named prototype resources and current
Billing/credits. If state empty but AWS inventory remains, or an access error
prevents inspection, T15 is not passed. Check specifically the two Scheduler
schedules/group, three Lambdas and mapping, three tables, API, event bus/rule,
both queues, IAM roles and log groups. Do not delete the shared account, other
roles, default event bus, default Scheduler group, or unrelated resources.

A saved plan and local state may contain private IDs and sensitive information.
Keep the original until cleanup has been verified. The source archive must
exclude all private state, raw evidence and build artifacts. Mark all gates
honestly as PASS, FAIL, NOT RUN or BLOCKED with evidence references.
