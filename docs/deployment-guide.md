# Deployment guide — preparatory baseline

## Verified account configuration

- Region: Asia Pacific (Mumbai), `ap-south-1`.
- Login profile: `lanka-fresh`.
- Credential-process profile: `lanka-fresh-terraform`.
- Free Plan: previously evidenced by the team; check remaining credits and current plan again before deployment.
- No paid-plan upgrade and no personal expenditure.

The team has confirmed service console access and read-only CLI access to the core services. IAM role creation, PassRole, EventBridge target permissions and resource creation restrictions still require validation.

## Task 4.1 only

Follow the root README to install Python dependencies, run local tests and initialize/validate Terraform. Do not create any cloud resources.

## Task 5 gates (planned)

1. Complete Tasks 4.2–4.8 and pass local tests.
2. Recheck active Free Plan, credits, region and credentials.
3. Review a real Terraform plan and required IAM permissions.
4. Deploy only the approved small prototype.
5. Use synthetic inventory and execute the acceptance tests.
6. Capture redacted evidence and record the demonstration.
7. Remove resources using the reviewed cleanup procedure and confirm cleanup.

The full deployment and cleanup scripts will be provided in Task 4.8. The current project contains no deployable AWS resources.
