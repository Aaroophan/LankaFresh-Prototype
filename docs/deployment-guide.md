# Deployment guide — infrastructure baseline

## Verified account configuration

- Region: Asia Pacific (Mumbai), `ap-south-1`.
- Login profile: `lanka-fresh`.
- Credential-process profile: `lanka-fresh-terraform`.
- Free Plan: previously evidenced by the team; check remaining credits and current plan again before deployment.
- No paid-plan upgrade and no personal expenditure.

The team has confirmed service console access and read-only CLI access to the core services. IAM role creation, PassRole, EventBridge target permissions and resource creation restrictions still require validation.

## Task 4.5 local checks

Follow the root README to run local tests, build and check the three Lambda packages, and initialize/validate Terraform. No AWS credentials are required for those checks; provider initialization can access the public provider registry. Do not execute a real plan or create cloud resources.

## Task 5 gates (planned)

1. Complete Tasks 4.2–4.8 and pass local tests.
2. Recheck active Free Plan, credits, region and credentials.
3. Review a real Terraform plan and required IAM permissions.
4. Deploy only the approved small prototype.
5. Use synthetic inventory and execute the acceptance tests.
6. Capture redacted evidence and record the demonstration.
7. Remove resources using the reviewed cleanup procedure and confirm cleanup.

The Terraform definitions exist, but no deployment has been performed. The full deployment and cleanup scripts are Task 4.8. The account-ID guard is mandatory for a real plan; use the verified account ID privately, never commit it. Rebuild packages before planning and keep the exact packages and saved plan together until apply. Review all project restrictions and the remaining credit balance before any live action.
