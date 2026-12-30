# Lanka Fresh — Minimal Cloud Prototype

CS5213 — Enterprise Software Architecture  
University of Moratuwa | Phase 3, Task 4.1 — Project Scaffolding

## Status

This is the **Task 4.1 baseline**, not a deployed application. It contains the project structure, Python packaging and dependencies, shared helpers, Terraform provider configuration, planned interface documentation and local scaffold tests.

The three Lambda entry points deliberately raise `NotImplementedError`. There are no provisionable AWS resources in the Terraform configuration yet. Inventory, order processing, outbox publication and cloud infrastructure are implemented in subsequent tasks.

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

**Do not run `terraform apply` or `terraform destroy` during Task 4.1.** The real resource configuration and deployment procedures will be added in Tasks 4.5 and 4.8. Live deployment belongs to Task 5.

## 5. Project structure

```text
LankaFresh-Prototype/
  README.md
  pyproject.toml
  requirements-dev.txt
  .gitignore
  .gitattributes
  src/
    order_management/
    inventory/
    outbox_publisher/
    lanka_fresh_common/
  infrastructure/
    versions.tf
    providers.tf
    variables.tf
    locals.tf
    terraform.tfvars.example
    README.md
  scripts/
    README.md
  tests/
    unit/
    integration/
  docs/
    architecture.md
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
| 4.1 | Project scaffolding | Baseline supplied; verify locally |
| 4.2 | Inventory context and synthetic data | Not implemented |
| 4.3 | Order Management context | Not implemented |
| 4.4 | Transactional Outbox | Not implemented |
| 4.5 | AWS infrastructure and IAM | Not implemented |
| 4.6 | API testing client | Not implemented |
| 4.7 | Complete test suite | Not implemented |
| 4.8 | Deployment and cleanup tooling, documentation | Not implemented |

## Completion of this step

The scaffold is complete when the Python environment installs successfully, all local scaffold tests pass, and Terraform initialization and validation succeed on the team's machine. No AWS resources need to be created.

See `docs/implementation-status.md` for the verification performed when preparing this ZIP and the checks still pending on Windows.
