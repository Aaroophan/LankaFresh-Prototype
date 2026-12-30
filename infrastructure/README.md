# Terraform foundation — Task 4.1

This directory contains only the Terraform version/provider requirements, provider configuration, variables, resource-name conventions and shared tags. It intentionally contains **zero AWS resource blocks**.

From the project root:

```powershell
terraform -chdir=infrastructure fmt -check -recursive
terraform -chdir=infrastructure init -backend=false
terraform -chdir=infrastructure validate
```

The provider is retrieved from the registry during initialization. Save the generated `.terraform.lock.hcl` in version control. Use a local `terraform.tfvars` (ignored by Git) if overrides are needed. The confirmed Mumbai region and credential-process profile are defaults. An optional account-ID guard is available to reduce deployment to the wrong account; no actual account identifier is embedded in this project.

Task 4.5 will add REST API, Lambda, DynamoDB, EventBridge, Scheduler, SQS, CloudWatch and least-privilege IAM resources. Local Terraform state is the intended state strategy. Deployment packages must include each individual Lambda package and `lanka_fresh_common`, with both packages at the ZIP root, not a nested `src/` directory.

Task 4.1 does not run a plan or apply. No IAM permissions or resource quotas are proven by static configuration validation. Actual AWS provisioning is reserved for Task 5.
