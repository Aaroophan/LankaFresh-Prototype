# Terraform configuration — Task 4.8

This directory defines the complete infrastructure for the minimal synthetic-data order slice. It does not deploy by itself. AWS provider 6.x, the existing provider lock file, `ap-south-1`, and `lanka-fresh-terraform` remain the baseline.

## Local verification (no AWS writes or plan)

From the project root:

```powershell
.\.venv\Scripts\python.exe scripts/package_lambdas.py
.\.venv\Scripts\python.exe scripts/package_lambdas.py --check
terraform -chdir=infrastructure fmt -check -recursive
terraform -chdir=infrastructure init -backend=false -lockfile=readonly
terraform -chdir=infrastructure validate
```

The packager uses only the Python standard library. It writes three isolated ZIPs and a manifest to `build/lambdas/` (ignored by Git). Terraform checks both the ZIP hashes and current Python source hashes. Rebuild after changing a source file; do not modify or rebuild the artifacts between a saved real plan and its application.

`terraform validate` checks the configuration with the installed provider schema but does not establish resource permissions or live AWS behavior. If `fmt -check` lists files, run `terraform -chdir=infrastructure fmt -recursive` and repeat the check.

## Account guard and deployment boundary

The `expected_account_id` variable is required for real plans and applies, and the AWS provider enforces the match with `allowed_account_ids`. Set it privately via `TF_VAR_expected_account_id` in Task 5. The approved runner refuses tfvars/overrides, alternate workspaces, nondefault resource prefixes and unexpected resource addresses. No account identifier or credential is embedded in Git. Local validation does not need that value.

Keep the current Free Plan; stop on account restrictions instead of changing the plan or granting broad permissions. Do not run a real plan, apply or destroy during Task 4.8. The runner in `scripts/deployment.py` enforces reviewed saved plans and configuration/cleanup verification; actual AWS permissions and behavior are Task 5. See `../docs/deployment-guide.md` for the runbook.

See `../docs/infrastructure-contract.md` for the resources, permissions, outputs, and known limitations.
