# Local scripts — Task 4.5

The synthetic inventory script and offline Lambda packager are implemented. Client and live deployment scripts remain planned.

| File | Planned step |
|---|---|
| seed_inventory.py | 4.2 (implemented; dry run by default) |
| package_lambdas.py | 4.5 (implemented; offline ZIP build/check) |
| place_order.py | 4.6 |
| get_order.py | 4.6 |
| inspect_inventory.py | 4.6 |
| verify_event.py | 4.6 |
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
