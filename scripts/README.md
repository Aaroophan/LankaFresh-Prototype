# Local scripts — Task 4.7

The synthetic inventory script, offline Lambda packager and unified prototype client are implemented. Deployment and cleanup scripts remain planned.

| File | Planned step |
|---|---|
| seed_inventory.py | 4.2 (implemented; dry run by default) |
| package_lambdas.py | 4.5 (implemented; offline ZIP build/check) |
| prototype_client.py | 4.6 (preview, signed POST/GET, read-only record inspection, SQS verification, demo and evidence export) |
| deploy.ps1 | 4.8 |
| cleanup.ps1 | 4.8 |

Future scripts should use the configured AWS credential-process profile through the standard SDK/CLI credential chain. They must not contain permanent credentials or account-specific secrets. Live scripts must be explicit about the resources they modify.


## Task 4.2 safe preview

```powershell
.\.venv\Scripts\python.exe scripts/seed_inventory.py
```

This prints the five records without constructing an AWS session. Live seeding is deferred to Task 5. Explicit `--apply` mode requires an expected account ID and uses create-only conditional writes; rerunning it never resets existing stock.


## Task 4.5 Lambda packaging

```powershell
.\.venv\Scripts\python.exe scripts/package_lambdas.py
.\.venv\Scripts\python.exe scripts/package_lambdas.py --check
```

Creates or verifies the three ZIPs and `manifest.json` in `build/lambdas/`. Each archive contains only its own Python package and `lanka_fresh_common/`; AWS Lambda supplies Boto3 at runtime. No network calls or new dependencies. Do not commit generated packages. Rebuild before a real plan.

## Task 4.6 client preview (offline)

```powershell
.\.venv\Scripts\python.exe scripts/prototype_client.py --help
.\.venv\Scripts\python.exe scripts/prototype_client.py preview-order --product-id PROD-001 --quantity 2 --idempotency-key demo-order-001
```

No Terraform state, AWS session or HTTP request is required for preview. The single CLI replaces the four previously planned scripts to share authentication, configuration and evidence handling. Live commands require `--live` and a privately supplied expected account ID. See `docs/testing-client.md` for the full command reference. Do not run live commands before Task 5.


## Task 4.7 offline regression and acceptance

No additional script or dependency is required for test execution. Run `.\.venv\Scripts\python.exe -m pytest --lf-report task-4-7-offline.json` and explicitly select `tests/integration -q` without the live flag to verify the skip gate. The future live suite reuses `prototype_client.py` and requires verified account, pristine seed data and a new report file. See `tests/integration/README.md`; do not use `--lf-live` until Task 5.
