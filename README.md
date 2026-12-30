# Lanka Fresh — Minimal Cloud Prototype

CS5213 — Enterprise Software Architecture  
University of Moratuwa | Phase 3, Task 4.3 — Order Management Context

## Status

This is the **Task 4.3 implementation**, not a deployed application. It extends the verified Task 4.2 Inventory context with order intent persistence, REST API handling, reservation coordination, atomic acceptance/outbox persistence and pending-order recovery.

Inventory and Order Management are implemented. The Outbox Publisher still deliberately raises `NotImplementedError`; publication/recovery of events is Task 4.4. There are no provisionable AWS resources in Terraform yet. No live AWS writes are required. See `docs/order-management-contract.md` and `docs/inventory-contract.md`.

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

## 4. Validate the Terraform foundation

```powershell
terraform -chdir=infrastructure fmt -check -recursive
terraform -chdir=infrastructure init -backend=false
terraform -chdir=infrastructure validate
```

`init` downloads the provider from the Terraform registry; these commands do not provision AWS infrastructure. If the formatting check fails, run `terraform -chdir=infrastructure fmt -recursive` and recheck.

The Terraform provider version is constrained to the 6.x series. Keep the generated `.terraform.lock.hcl` in Git after a successful local initialization. No lock file is fabricated in this scaffold.

**Do not run `terraform apply` or `terraform destroy` during Tasks 4.1–4.8.** The real resource configuration and deployment procedures will be added in Tasks 4.5 and 4.8. Live deployment belongs to Task 5.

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
    outbox_publisher/
    lanka_fresh_common/
  infrastructure/
    versions.tf
    providers.tf
    variables.tf
    locals.tf
    terraform.tfvars.example
    README.md
  data/
    inventory.json
  scripts/
    seed_inventory.py
    README.md
  tests/
    unit/
    integration/
  docs/
    architecture.md
    inventory-contract.md
    order-management-contract.md
    api-contract.md
    event-contract.md
    test-plan.md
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
| 4.3 | Order Management context | Implemented; offline verification supplied |
| 4.4 | Transactional Outbox publisher and recovery | Acceptance persistence implemented in 4.3; publisher pending |
| 4.5 | AWS infrastructure and IAM | Not implemented |
| 4.6 | API testing client | Not implemented |
| 4.7 | Complete test suite | Not implemented |
| 4.8 | Deployment and cleanup tooling, documentation | Not implemented |

## Completion of this step

Run the full local test suite (expected 117 passing tests) and Terraform regression checks before committing Task 4.3. The optional inventory preview performs no AWS calls.

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe scripts/seed_inventory.py
```

Do not pass `--apply` to the seed script until the Task 5 deployment has been explicitly verified. No AWS resources need to be created now.

See `docs/implementation-status.md` for patch verification and the checks still pending on Windows. Do not deploy until Task 5.
