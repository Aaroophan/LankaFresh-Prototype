# Lanka Fresh — Minimal Cloud Prototype

CS5213 — Enterprise Software Architecture  
University of Moratuwa | Phase 3, Task 4.7 — Acceptance Testing

## Status

This is the **Task 4.7 implementation**, not a deployed application. The application, Terraform definitions, operator CLI, offline regression suite and opt-in AWS acceptance suite are implemented. No cloud resources have been created. See `docs/test-plan.md` and `tests/integration/README.md`; deployment and cleanup tooling remain Task 4.8.

## Objective

Implement a narrow, AWS-based slice of the submitted Lanka Fresh architecture: place an order, reserve stock and publish `OrderPlaced`. Keep the Order Management and Inventory bounded contexts separate. The prototype stops at `PENDING_PAYMENT`; payments, loyalty, fulfilment and ERP integration are excluded.

## Environment

| Component | Configuration |
|---|---|
| Local Python | 3.14.3 (team environment) |
| Lambda runtime target | `python3.14` |
| Python package compatibility | 3.12–3.14; target runtime remains 3.14 |
| Infrastructure | Terraform, AWS provider 6.x |
| AWS project region | `ap-south-1` (Mumbai) |
| CLI login profile | `lanka-fresh` |
| Terraform / SDK profile | `lanka-fresh-terraform` |
| Resource prefix | `lanka-fresh-prototype` |
| Personal expenditure | USD 0; no paid-plan upgrade |

The team has already verified console access, read-only CLI access to core services, browser-based login and the credential-process profile. Resource creation permissions are not yet verified.

## 1. Open the project on Windows

Extract the ZIP into `C:\ASV\MSc\Semester 3\ESA\Project`. Open PowerShell in the extracted `LankaFresh-Prototype` directory.

```powershell
Set-Location 'C:\ASV\MSc\Semester 3\ESA\Project\LankaFresh-Prototype'
code .
```

## 2. Set up Python

Use the installed Python 3.14 interpreter. These commands use the virtual environment directly and do not require changing PowerShell execution policy.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

The dependency installation requires access to the Python package index. The tests use no live AWS services or AWS credentials.

## 3. Restore the AWS profile for later use

The profiles have already been configured; do not recreate them or generate access keys.

```powershell
$env:AWS_PROFILE = "lanka-fresh-terraform"
$env:AWS_REGION = "ap-south-1"
```

Optional read-only verification:

```powershell
aws sts get-caller-identity
```

If the login has expired, use `aws login --profile lanka-fresh` and repeat the identity check. Never commit the output of credential export, access keys, session tokens or the AWS configuration directory.

## 4. Build and validate the infrastructure locally

```powershell
.\.venv\Scripts\python.exe scripts/package_lambdas.py
.\.venv\Scripts\python.exe scripts/package_lambdas.py --check
terraform -chdir=infrastructure fmt -check -recursive
terraform -chdir=infrastructure init -backend=false -lockfile=readonly
terraform -chdir=infrastructure validate
```

`init` downloads the provider from the Terraform registry; these commands do not provision AWS infrastructure. If the formatting check fails, run `terraform -chdir=infrastructure fmt -recursive` and recheck.

The packager creates three deterministic ZIPs and a source-hash manifest in ignored `build/lambdas/`. Terraform refuses stale or missing artifacts before planning. The existing AWS provider lock file is retained; no extra Terraform provider is required. Supply the verified account ID privately before a real plan, not in Git.

**Do not run a real `terraform plan`, `apply`, or `destroy` during Task 4.7.** Task 4.8 will add deployment and cleanup tooling. Live cloud verification belongs to Task 5.

## 5. Project structure

```text
LankaFresh-Prototype/
  README.md
  pyproject.toml
  requirements-dev.txt
  .gitignore
  .gitattributes
  src/
    order_management/  # handler, models, repository, service, Inventory client
    inventory/    # handler, models, DynamoDB repository
    outbox_publisher/  # handler, models, repository, service, EventBridge client
    lanka_fresh_common/
  infrastructure/
    versions.tf
    providers.tf
    variables.tf
    locals.tf
    terraform.tfvars.example
    packaging.tf, lambda.tf, dynamodb.tf, iam.tf, cloudwatch.tf
    apigateway.tf, eventbridge.tf, scheduler.tf, sqs.tf, outputs.tf
    README.md
  build/lambdas/  # generated, ignored by Git
  data/
    inventory.json
  scripts/
    seed_inventory.py
    package_lambdas.py
    prototype_client.py
    README.md
  tests/
    conftest.py
    unit/
    integration/  # explicit opt-in only
  docs/
    architecture.md
    inventory-contract.md
    order-management-contract.md
    outbox-publisher-contract.md
    infrastructure-contract.md
    api-contract.md
    event-contract.md
    test-plan.md
    testing-client.md
    deployment-guide.md
    implementation-status.md
  evidence/
    README.md
```

## 6. Git (optional for now)

If this directory is not already within a Git repository:

```powershell
git init
git add .
git status --short
```

Review the staged files before committing. Do not add `.venv`, Terraform state, raw evidence or credentials. If Git identity is already configured, create a local baseline commit:

```powershell
git commit -m "Task 4.1: scaffold Lanka Fresh prototype"
```

No remote repository or push is required.

## 7. Implementation sequence

| Step | Scope | State |
|---|---|---|
| 4.1 | Project scaffolding | Verified by team on Windows; baseline d01076c |
| 4.2 | Inventory context and synthetic data | Verified on Windows; baseline c5c759f |
| 4.3 | Order Management context | Verified on Windows; baseline bfb1658 |
| 4.4 | Transactional Outbox publisher and recovery | Verified on Windows; baseline f9a5a30 |
| 4.5 | AWS infrastructure and IAM | Verified on Windows; baseline b0d64e9 |
| 4.6 | API testing client | Verified on Windows; baseline c16230b |
| 4.7 | Complete test suite | Offline regression and opt-in live acceptance implemented; live execution pending |
| 4.8 | Deployment and cleanup tooling, documentation | Not implemented |

## Completion of this step

Run the offline suite, save a new report and verify the live-test gate. These commands do not contact AWS. Choose a different report filename if the file already exists.

```powershell
.\.venv\Scripts\python.exe -m pytest --lf-report task-4-7-offline.json
.\.venv\Scripts\python.exe -m pytest tests/integration -q
Get-Content evidence\raw\task-4-7-offline.json -Raw | ConvertFrom-Json | Select-Object mode, complete, exitCode, counts
git check-ignore evidence/raw/task-4-7-offline.json
.\.venv\Scripts\python.exe scripts/package_lambdas.py --check
terraform -chdir=infrastructure fmt -check -recursive
terraform -chdir=infrastructure validate
```

Expect 261 passing offline cases and 12 skipped integration cases without `--lf-live`. Reports store test identities, outcomes and timings, not credential or log contents. A skipped case is not proof of cloud behaviour.

Do not enable `--lf-live`, seed live inventory, run a real Terraform plan/apply/destroy or run the operator CLI with `--live` until Task 5. See `tests/integration/README.md` for the future live command, prerequisites and fault/cleanup checks. See `docs/implementation-status.md` for preparation verification and limitations.
