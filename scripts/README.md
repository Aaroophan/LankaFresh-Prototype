# Local scripts — planned

No executable AWS client or provisioning scripts are included at Task 4.1.

| File | Planned step |
|---|---|
| seed_inventory.py | 4.2 (synthetic inventory and seeding entry point) |
| place_order.py | 4.6 |
| get_order.py | 4.6 |
| inspect_inventory.py | 4.6 |
| verify_event.py | 4.6 |
| deploy.ps1 | 4.8 |
| cleanup.ps1 | 4.8 |

Future scripts should use the configured AWS credential-process profile through the standard SDK/CLI credential chain. They must not contain permanent credentials or account-specific secrets. Live scripts must be explicit about the resources they modify.
