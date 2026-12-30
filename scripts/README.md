# Local scripts — Task 4.2

The synthetic inventory script is implemented. All other clients and provisioning scripts remain planned.

| File | Planned step |
|---|---|
| seed_inventory.py | 4.2 (implemented; dry run by default) |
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
