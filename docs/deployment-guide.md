# Deployment guide — Task 4.8 handoff

**Implementation is complete; no AWS resources have been created.** Everything
from Section 2 onward that uses `--live`, an AWS identity, or a Terraform plan
is for **Task 5 only**. Do not run a real plan/apply/destroy during Task 4.8.

## 1. Local preparation (no AWS resource calls)

Use Windows PowerShell 5.1 and Python 3.14.3 from the existing project root.
If starting from the source archive, first create `.venv` and install
`requirements-dev.txt`; existing users keep their environment. Terraform
provider initialization may contact the public registry, not the AWS account.

```powershell
Set-Location 'C:\ASV\MSc\Semester 3\ESA\Project\LankaFresh-Prototype'
terraform -chdir=infrastructure init -backend=false -lockfile=readonly
.\.venv\Scripts\python.exe scripts/deployment.py local-check
.\.venv\Scripts\python.exe -m pytest --lf-report task-4-8-offline.json
.\.venv\Scripts\python.exe -m pytest tests/integration -q
```

Choose a fresh evidence filename on every run. Local check builds and verifies
the three isolated ZIPs, checks tool versions, Terraform formatting and provider
schema validation. Expect 313 offline passes and 12 live skips. These tests do
not prove cloud permission or deployment. If PowerShell script execution is
permitted, `.\scripts\deployment.ps1 local-check` is an equivalent thin wrapper;
the Python command works without modifying execution policy.

## 2. Task 5: human cost and permission gate

1. Confirm the **active Free account plan** (not Paid), remaining credit
   balance, expiry, no outstanding personal charges, and Mumbai region in the
   AWS console. Save a redacted Billing screenshot. The earlier credit evidence
   is historical, not proof of today's balance. Do not upgrade or add a payment
   method to work around a restriction.
2. The approved prototype credit envelope is USD 5, not an AWS-enforced cap.
   Confirm at least USD 5 in remaining credits; budget for no more than seven
   days, preferably finish and destroy the same day. Recheck Billing before
   applying, after the acceptance/failure demonstrations and after cleanup.
   Stop new workload when the balance has decreased by USD 5, the remaining
   balance is insufficient, a plan restriction appears or any unexpected charge
   is displayed. Billing data may lag; usage limits are also mandatory.
3. Target at most 100 test orders, 1,000 API requests, 10,000 Lambda invocations,
   20,000 DynamoDB read/write request units, under 10 MB synthetic data,
   1,000 events and 5,000 queue requests. These are ceilings for the entire
   exercise, not load-test targets. Keep the automated acceptance run isolated
   and use only one new order per fault demonstration.
4. Verify the existing `lanka-fresh-terraform` profile is valid. If expired,
   refresh with `aws login --profile lanka-fresh`, not permanent access keys.
   The credential-process profile must remain configured.
5. Operator creation, `iam:PassRole`, configuration inspection, seed, API,
   logs, controlled fault injection and deletion permissions are not proved by
   local tests or console visibility. Do not grant AdministratorAccess, edit
   project protective policies, or broaden workload IAM. If denied, stop and
   document the blocker; if some resources already exist, prioritize safe
   cleanup. Do not switch regions/accounts.

AWS's [Free account plan guidance](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)
explains expiry and credit tracking. A valid current Free Plan is the required
condition, not a promise that every service or action is available.

## 3. Task 5: read-only preflight and configuration

From the project root, set the verified account privately. Do not paste it into
the repository, screenshots or submission. The runner fixes the profile,
region and prefix to the approved defaults; use the local default Terraform
workspace/state only. Do not create `terraform.tfvars` or use overrides with the
runner. `TF_VAR_expected_account_id` is the only supported variable override.

```powershell
$py = '.\.venv\Scripts\python.exe'
$op = 'scripts/deployment.py'
$env:AWS_PROFILE = 'lanka-fresh-terraform'
$env:AWS_REGION = 'ap-south-1'
$env:TF_VAR_expected_account_id = Read-Host 'Verified project account ID (private)'
$runId = 'deploy-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$credits = Read-Host 'Current remaining credit balance in USD (decimal)'
& $py $op preflight --live --run-id $runId --confirm-free-plan --credits-usd $credits
```

**Only supply `--confirm-free-plan` after personally checking Billing.**
`preflight` verifies STS identity, package integrity, Terraform validation,
default workspace, empty state and absence of existing expected resource names
in Mumbai, plus the four global IAM roles. It makes read-only AWS calls, not a
plan or resource creation. It writes a sanitized summary under
`evidence/raw/deployment/<runId>/preflight/checks.json`. Access denied does not
mean absent. A collision blocks creation; do not import or delete another
deployment. Successful preflight does not establish creation permission.
Stop on any nonzero exit code throughout this runbook.

## 4. Task 5: plan, review and apply

Do not edit Terraform, source code, the provider lock, ZIPs, manifest or state
between a plan and its application. The runner binds the saved plan to SHA-256
fingerprints of all these inputs. Use a fresh run ID after failed planning;
do not overwrite a saved plan.

```powershell
& $py $op plan --live --run-id $runId --confirm-free-plan --credits-usd $credits
& $py $op show-plan --live --run-id $runId --kind create
```

Expect exactly **42 creates, 0 changes, 0 destroys** for a clean deployment.
Review the full human-readable plan locally, not just the count/hash. Check
the approved resource names, Mumbai, fixed account, on-demand tables, three
128 MB Lambda functions, IAM resource scopes, event routing, two five-minute
schedules, seven-day logs/queues and no unrelated or costly resources.
Stop on any unexpected permission/resource/configuration. The script checks
exact addresses, actions, variables, and absence of drift; this complements
rather than replaces plan review.

Saved plans, state, plan JSON and raw Terraform terminal output may contain
sensitive values. The runner saves the binary plan and a private fingerprint
record in the ignored `evidence/raw/deployment/<runId>/create/` folder. Do not
share these files or raw `terraform show -json` output. See
[Terraform saved-plan mode](https://developer.hashicorp.com/terraform/cli/commands/apply)
and [plan sensitivity](https://developer.hashicorp.com/terraform/cli/commands/plan).

Only after reviewing the exact plan and rechecking current Free Plan/credits:

```powershell
$credits = Read-Host 'Rechecked current remaining credit balance in USD'
$approved = Read-Host 'SHA-256 of the reviewed CREATE plan'
& $py $op apply --live --run-id $runId --confirm-free-plan --credits-usd $credits --approve-plan $approved
```

No `-auto-approve` and no new implicit plan are used. Terraform applies only
the already reviewed saved plan. The SHA is an explicit operator approval of
the artifact; it is not an automatic cost or IAM approval. A one-use attempt
record prevents blind replay. On a partial failure, retain the existing state,
do not re-run `apply`, and see the operational runbook. Clean up the tracked
partial deployment with a separately reviewed destroy plan if necessary.

## 5. Task 5: independent AWS verification

```powershell
& $py $op verify --live --run-id $runId
```

This checks that Terraform state contains all 42 expected managed instances
and that the 22 named/identified resource groups exist in AWS with their
expected configuration, including:

- Lambda runtime, handler, architecture, memory, timeout, code hash, execution
  role and environment wiring; three log retention settings.
- DynamoDB partition key/types, active on-demand tables and outbox stream;
  enabled stream mapping, INSERT filter, retry age and partial batch response.
- SQS queue URLs/attributes and rule-scoped policy; custom bus, rule, target,
  retry policy and delivery DLQ.
- Two enabled recovery schedules and group/targets/inputs; asynchronous retry
  limits, four role identities, inline/trust policy documents and absence of
  attached managed policies.
- Regional API, exact resource paths, IAM methods, Lambda integration,
  invocation resource policy, stage and throttling.

`verified.json` records the inspected resource groups and state count without
raw ARNs or endpoints. Strict comparisons may stop on differences or eventual
consistency: inspect and explain them; never weaken verification merely to get
a green result. Read-only API access is required for these checks in addition
to the original deployment permissions. Configuration verification does not
prove functional behaviour; the acceptance run is next.

Keep Terraform state/outputs private. Read deployment outputs only locally
with `terraform -chdir=infrastructure output` or the existing client. Capture
redacted screenshots instead of sharing raw output.

## 6. Task 5: initialize synthetic inventory

Only after successful resource verification, preview and seed the exact
Terraform-managed Inventory table. No production data, personal data or
automatic stock reset is allowed.

```powershell
& $py scripts/seed_inventory.py
& $py scripts/seed_inventory.py --apply --table lanka-fresh-prototype-inventory --profile lanka-fresh-terraform --expected-account-id $env:TF_VAR_expected_account_id
```

Expected first seed: `{"created": 5, "skipped": 0}`. Existing records are never
overwritten. If partially seeded or skipped, inspect all five stock records;
do not run acceptance unless its pristine-stock and new-identity conditions
are met. Use `prototype_client.py --live inspect-inventory --product-id PROD-001`
(and the other four IDs), or the DynamoDB console with redaction.

## 7. Task 5: live acceptance, failures and demonstration

Run the twelve live acceptance cases **before other order demonstrations**.
Do not automatically retry a failed suite.

```powershell
$acceptId = Get-Date -Format 'yyyyMMdd-HHmmss'
& $py -m pytest tests/integration --lf-live --lf-run-id $acceptId --lf-profile lanka-fresh-terraform --lf-report "accept-$acceptId.json" -x --tb=short
```

Expect 12 passes, exit 0, report `mode=LIVE`, `complete=true`, no skipped/not-run.
The suite sends at most seven POST requests and reserves 2 Rice and 3 Bread
units. A failed request can already have committed; reconcile the same key,
not a replacement. See `tests/integration/README.md` for the exact test
identities and required seed data. Read the report and retain evidence.
**T08, T11 and T15 remain separate controlled evidence gates.**

After clean acceptance, follow `operational-runbook.md` for controlled T08 and
T11. Only use the spare synthetic Sugar/Milk stock and a single new identity
for each scenario. If not safe or permitted, record the live gate as not run;
do not fabricate evidence.

For a clean recorded demo use a fresh key on another available product after
acceptance/fault checks. Verify actual remaining stock first. This may consume
one additional order:

```powershell
$demoKey = 'record-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
& $py scripts/prototype_client.py --live --evidence "$demoKey.json" demo --product-id PROD-002 --quantity 1 --idempotency-key $demoKey
```

Use the generated CLI evidence, AWS screenshots, acceptance results and
recording to demonstrate place order, reserve stock (physical stock unchanged),
durable acceptance/outbox, actual SQS receipt. No payment is collected.
Capture and redact evidence before destruction.

## 8. Task 5: reviewed cleanup and T15

Stop all demo clients; restore any temporary fault policy. Confirm no further
recording/testing is needed. Do not destroy other workloads. Use the same
checkout, local state, packages, profile, account and region. Keep all private
state/plan files until removal is independently verified.

```powershell
$cleanupId = 'cleanup-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
& $py $op destroy-plan --live --run-id $cleanupId
& $py $op show-plan --live --run-id $cleanupId --kind destroy
```

For a full deployment expect **42 deletes, no creates/updates**. For a partial
deployment the runner permits only the exact current tracked subset; review
that subset and verify every target belongs to this prototype. No credit gate
blocks cleanup. Review the entire destroy plan; this irreversibly removes
synthetic data, messages and logs.

```powershell
$destroyHash = Read-Host 'SHA-256 of the reviewed DESTROY plan'
& $py $op destroy-apply --live --run-id $cleanupId --approve-plan $destroyHash
& $py $op verify-cleanup --live --run-id $cleanupId
```

The final command requires empty state and independently checks exact names
and captured API/mapping IDs for the prototype across AWS services, with up to
four absence checks (25-second spacing). Access denied is not absence. A pass
produces `evidence/raw/deployment/<cleanupId>/destroy/cleanup-verified.json`
with status `ABSENCE_VERIFIED`. This is scoped to the known prototype, not a
claim of account-wide resource absence. Inspect Billing and the relevant
consoles again, allowing for usage-reporting delay. If an orphan remains,
retain state/evidence and investigate exact ownership before any reviewed
manual deletion. Do not use account-wide deletion, `terraform state rm`, state
file deletion, `-target`, forced unlock, or blind repeated apply.

Remove only the temporary environment variable after verification:

```powershell
Remove-Item Env:\TF_VAR_expected_account_id
```

## 9. Submission source archive

The provided archive is a clean source snapshot, including the genuine
provider lock and docs, with no Git history, state, credentials, raw evidence,
ZIP build outputs or virtual environment. Once the team commits Task 4.8,
reproduce it from the final commit (from the repository root):

```powershell
git status --short
git archive --format=zip --prefix=LankaFresh-Prototype/ --output=../LankaFresh-Prototype.zip HEAD
```

A clean repository is required so `HEAD` reflects reviewed code. The ZIP does
not contain deployment evidence. Submit only approved redacted evidence
separately. The operational runbook and test-plan traceability establish the
remaining Task 5 work; no live result is claimed by the Task 4 source archive.
