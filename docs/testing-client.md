# API testing client — Task 4.6

## Purpose and scope

`scripts/prototype_client.py` is the single operator CLI for the deployed academic prototype. It consolidates the originally planned order submission, order retrieval, inventory inspection and event verification scripts. It uses the existing Python environment and Boto3/Botocore; no additional dependencies, Lambda code changes or Terraform resources are required.

Task 4.6 is implementation and offline verification only. **Do not use `--live`, seed with `--apply`, or execute a real Terraform plan or apply until Task 5.**

## Safe offline checks

From the repository root in Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe scripts/prototype_client.py --help
.\.venv\Scripts\python.exe scripts/prototype_client.py preview-order --product-id PROD-001 --quantity 2 --idempotency-key demo-order-001
```

Preview validates the same fields as the public API, prints the intended request and deterministic expected order and event IDs, and does not read Terraform state, discover credentials, construct an AWS session, or send a request. It is labelled `PREVIEW`; it does not demonstrate a completed order.

## Deployment discovery and safety

After Task 5 has deployed the resources, the client reads `terraform -chdir=infrastructure output -json`. It uses `aws_region`, `api_base_url`, `dynamodb_table_names`, and `verification_queue_url`. The command reads local state; it does not run a plan or deploy resources. The optional global `--outputs-file` accepts the same JSON format from a trusted local export. PowerShell 5.1 users should use UTF-8 (`Set-Content -Encoding UTF8`), not its default UTF-16 file output. Never commit output exports or state.

The live command requires an explicit global `--live` and `--expected-account-id` (or `TF_VAR_expected_account_id`). This value must be the previously verified project account; do not substitute an account ID discovered from an untrusted file. The client pins Mumbai, validates the HTTPS API Gateway stage URL, ensures consistent table names and verifies that the SQS queue URL matches the account and naming prefix. It checks STS caller identity using the selected profile before any prototype operation. Terraform output files must still be trusted: URL validation and STS cannot independently attest which account owns an API Gateway ID.

It defaults to `lanka-fresh-terraform`; use global `--profile` only when necessary. The credential-process profile obtains refreshed temporary credentials through the AWS CLI. If login has expired, run `aws login --profile lanka-fresh`. Never export or paste credential contents. The API client signs each request locally using Botocore `SigV4Auth` with service `execute-api`, region `ap-south-1`, the exact JSON request bytes and the Idempotency-Key header. The session token is included in signing when available. TLS certificate verification remains enabled and redirects are refused. No automatic HTTP POST retry is performed. The HTTP timeout is 35 seconds (longer than the configured 29-second integration timeout); a timeout is not a definitive stock rejection.

## Commands

All options listed before a subcommand are global. Use the original key or the actual deterministic order ID for inspection. `--customer-id` defaults to `CUST-001`; `--polls` is 1–12, default 6.

| Command | Required subcommand arguments | Operation |
|---|---|---|
| `preview-order` | `--product-id`, `--quantity`, `--idempotency-key` | Offline request preview |
| `place-order` | `--product-id`, `--quantity`, `--idempotency-key` | Signed POST |
| `get-order` | `--order-id` or `--idempotency-key` | Signed GET |
| `inspect-order` | `--order-id` or `--idempotency-key` | Strongly consistent Orders GetItem |
| `inspect-inventory` | `--product-id`; optional order identity | Strongly consistent stock and reservation decision GetItem |
| `inspect-outbox` | `--order-id` or `--idempotency-key` | Strongly consistent Outbox GetItem |
| `verify-event` | `--order-id` or `--idempotency-key`; optional `--polls` | Compare SQS event to durable outbox |
| `demo` | `--product-id`, `--quantity`, `--idempotency-key`; optional `--polls` | One new order and end-to-end evidence |

Optional global `--evidence NAME.json` saves the same JSON printed to the terminal under `evidence/raw/`. Choose a new simple filename; existing files are not overwritten. The `mode` is PREVIEW or LIVE. Raw evidence remains private and ignored by Git. Review/redact internal records and IDs for submission. The tool prints no signed headers, access keys, session tokens or SQS receipt handles; raw HTTP error messages are omitted because gateways can include signed-request/principal metadata.

## Future Task 5 examples — do not run now

After deployment, valid outputs and safe seeding, set the expected account privately using your already verified account ID. Do not commit it or share credentials. The following commands assume an isolated demonstration environment and the existing credential-process profile.

```powershell
$env:TF_VAR_expected_account_id = Read-Host 'Verified 12-digit AWS project account ID'
$python = '.\.venv\Scripts\python.exe'
$client = 'scripts/prototype_client.py'
$key = 'demo-order-001'
```

Run one order and observe its result (choose either the separate commands or the `demo` command for this key, not both):

```powershell
& $python $client --live --evidence place-order-001.json place-order --product-id PROD-001 --quantity 2 --idempotency-key $key
& $python $client --live get-order --idempotency-key $key
& $python $client --live inspect-order --idempotency-key $key
& $python $client --live inspect-inventory --product-id PROD-001 --idempotency-key $key
& $python $client --live inspect-outbox --idempotency-key $key
& $python $client --live --evidence event-001.json verify-event --idempotency-key $key
```

For a new, known unused key in a seeded and quiet test environment:

```powershell
& $python $client --live --evidence demo-001.json demo --product-id PROD-001 --quantity 2 --idempotency-key $key
```

The demo confirms that GET reports ORDER_NOT_FOUND, captures initial stock, checks no reservation exists for the key, submits one request, and retrieves the order and reservation. It verifies exact stock deltas and unchanged physical stock, then checks the outbox, independently receives an event via SQS, and re-reads publication status. The demonstration requires all four checks (`orderAccepted`, `stockReserved`, `outboxPublished`, `eventReceived`) to pass. Other concurrent purchases can affect the stock-delta check; isolate the demo rather than misclassify another order's effect. No automatic repeat POST or new key generation. If the order exists already, demo stops; use the individual GET/inspect/verify commands to reconcile it.

HTTP 201/200 and matching accepted data are evidence of acceptance; 202 means a recoverable pending intent, 404/409 may be business rejections, and a 503 or transport timeout may follow a commit. Preserve the original key and exact payload. A later purchase after a definitive rejection requires a new key. Do not submit a new key to recover an ambiguous order.

## SQS verification semantics

The queue receives an EventBridge envelope, not only the domain event payload. The verifier reads the durable outbox record, validates it using the implemented contract and compares the entire Detail with the received JSON. It also validates the outer version, source `lankafresh.order`, detail type `OrderPlaced`, expected region and account, and outer ID. The domain `eventId` is stable, while outer EventBridge IDs may differ on publication retries. A matching event may have been delivered before the publisher successfully finalized its outbox record, so the verifier reports publication state separately; the demo additionally requires `PUBLISHED`.

The command makes at most the selected number of receive calls (10-second long polling, maximum 10 messages per call, 30-second visibility). SDK read timeout is 15 seconds and there is one total SDK attempt per call. No SQS deletion, purge, send, or visibility-change call is made. Receiving still temporarily hides messages and increments their receive count; use only the dedicated verification queue. A bounded unsuccessful poll is **not** proof the event does not exist: delivery may be delayed, in flight or among unobserved messages. Wait until the message becomes visible again before re-verifying. Neither exactly-once delivery nor a strict polling completion time is promised.

## Operator permissions and evidence

The existing trusted academic deployment principal must have the following permissions for the specified prototype resources (not new permissions for the Lambda execution roles):

- `sts:GetCallerIdentity` for identity checking.
- `execute-api:Invoke` for the two IAM-authenticated demo routes.
- `dynamodb:GetItem` on the Orders, Inventory and Order Outbox tables for inspection.
- `sqs:ReceiveMessage` on the verification queue.

No direct database writes, queue deletion or administrative operations are performed by inspection. Only signed POST creates an order and invokes the existing application workflow. Actual permissions and Free Plan constraints are checked in Task 5.

Exit codes: 0 means the selected command succeeded (for `place-order` this requires confirmed acceptance; for `verify-event` a matching event; for `demo` all checks). 1 is failure/incomplete evidence, including a business rejection or pending submission, an unmatched event within the bound, or failure to save the requested evidence. 2 is a CLI argument/required-option error. The structured HTTP status and body code distinguish expected business outcomes during acceptance testing; an expected rejection is not a successful purchase. Error output avoids raw credential-provider, IAM and HTTP messages.

Local tests verify signing with synthetic credentials, request shapes using Botocore Stubber, error handling, evidence safety and mocked demonstration results. They do not prove real API Gateway signature acceptance, DynamoDB responses, IAM access, live routing or delivery. Task 5 supplies that evidence.


## Task 4.7 acceptance-suite usage

The opt-in pytest acceptance suite reuses the operator client for signed order submission, consistent read inspection and SQS matching. It also verifies an invalid raw signed request, unsigned denial and CloudWatch markers. In Task 5 the operator additionally needs `logs:FilterLogEvents` scoped to the two relevant Lambda log groups; do not add this to Lambda roles. The suite must run on pristine seeded stock before other demonstrations that reserve the same products. See `tests/integration/README.md` for guards, command, limits and report interpretation.
