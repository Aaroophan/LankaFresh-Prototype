# Order Management internal contract — Task 4.3

## Scope and ownership

Order Management owns Orders and Order Outbox. The Inventory Lambda owns the stock decision and is invoked synchronously using `inventory-contract.md`. Order Management has no Inventory table access. API authentication is enforced by IAM in API Gateway (Task 4.5), not by synthetic `customerId`. This single trusted academic operator API deliberately has a global idempotency-key namespace and is not a production multi-user authorisation design.

## Entry point and configuration

- Handler: `order_management.handler.lambda_handler`.
- REST API Gateway proxy events: `resource` `/orders` with `httpMethod` `POST`, or `/orders/{orderId}` with `httpMethod` `GET` and `pathParameters.orderId`.
- Direct IAM-authorised recovery invocation: `{"action":"recover_pending_orders"}`. This envelope is not a public HTTP route.
- Required environment variables: `ORDERS_TABLE_NAME`, `OUTBOX_TABLE_NAME`, `INVENTORY_FUNCTION_NAME`.
- Boto3 clients are created only during invocation.

The public API contract is in `api-contract.md`. `OrderRequest` independently validates the Inventory identifier/quantity restrictions without importing Inventory's package or sharing its database. The stable ID is `ORD-` plus the SHA-256 of the canonical JSON string representing the idempotency key; `requestHash` is the SHA-256 of the canonical JSON object with `customerId`, `productId`, `quantity`. The key identifies the same order even if the body differs; the differing body is rejected rather than obtaining a new order ID.

## Orders table

Default table: `lanka-fresh-prototype-orders`, string partition key `orderId`, no sort key.

| Field | Meaning |
|---|---|
| orderId | Stable ID |
| idempotencyKey, requestHash | Original request identity and validated-body hash |
| customerId, productId, quantity | Synthetic order fields |
| createdAt, updatedAt | UTC timestamps |
| status | `PENDING_STOCK`, `PENDING_PAYMENT` or `REJECTED` |
| reservationId | Present only in `PENDING_PAYMENT` |
| rejectionCode | Present only in `REJECTED` |

No TTL for orders or unpublished events. The prototype does not collect payment, release or commit stock, or proceed beyond `PENDING_PAYMENT`.

## Order processing

1. Strongly read order by stable ID. If absent, conditionally put a `PENDING_STOCK` intent (`attribute_not_exists(orderId)`). If creation races or its response is lost, strongly read the existing intent before doing any Inventory work. If no reliable intent can be established, return 503.
2. Compare the entire stored validated request (including idempotency key) with the incoming request. A different request returns 409 without invoking Inventory. An already accepted or rejected order replays its terminal outcome.
3. For a pending intent, invoke Inventory with its stable ID, product and quantity via Lambda `RequestResponse`. Check status 200, absence of `FunctionError`, valid JSON and exact order/product/quantity. Accept only matching `RESERVED` with `RES-<orderId>` or a matching `REJECTED` with the two allowed business codes and no reservation ID. All other outcomes, including conflict, invalid internal response, denied invocation, timeout and malformed response, are not stock rejections.
4. On confirmed reservation, use one `TransactWriteItems` across the Order-owned tables: conditional Orders `Update` (still pending with the same request hash) and conditional Outbox `Put` (event ID absent). The event is created with `PENDING` publication status. HTTP 201 is returned only after successful completion of this transaction.
5. On confirmed rejection, conditionally update the pending order to `REJECTED`; no OrderPlaced is written.
6. On a failed or uncertain transition, strongly read the order again. If terminal, replay the durable outcome (HTTP 200 for acceptance, 404/409 for rejection). Otherwise return 202 for the known durable pending intent. Do not infer failure from missing or ambiguous Inventory responses. The client can GET the order or replay the same request. This remains safe after Lambda/API Gateway timeouts.
7. A replay after definitive rejection cannot reserve later restocked inventory under the same order ID. Use a new order key for a new attempt.

## Recovery

EventBridge Scheduler will invoke the internal recovery action every five minutes (Task 4.5). It scans for `PENDING_STOCK` orders with pagination (`Limit=25` evaluated items per page; filtered empty pages still advance the cursor), reads the latest order and repeats the same Inventory call and conditional transition. Terminal states are not mutated again. A corrupt individual record or SDK failure is logged and counted; a scan-level failure raises a Lambda error. The returned summary contains `examined`, `accepted`, `rejected`, `pending`, `errors`, `completeScan`. Counts are observations within one recovery pass, not global business totals. Remaining runtime is checked before scans and per-order processing (35-second margin); unfinished work remains recoverable in DynamoDB.

The scan is deliberately simple for the small academic dataset (planned 100 orders). It restarts from the beginning every schedule; no durable scan checkpoint or production status index is included. Under a large backlog or repeated slow failures near the beginning, later records could be delayed. A production design must use indexed pending work with bounded retry/backoff and fair scheduling, operational alerting and manual reconciliation for persistent defects.

## Infrastructure handoff — Task 4.5

- Package `order_management/` and `lanka_fresh_common/` at the Lambda ZIP root. Do not package Inventory's code into Order Management.
- Configure three required environment variables above with Terraform-managed resource names.
- Orders table permissions: `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `Scan`. Outbox table permission: `dynamodb:PutItem` only for the conditional event put. DynamoDB transactions use the underlying item-action IAM permissions; no separate `dynamodb:TransactWriteItems` permission is necessary. Restrict to respective table ARNs.
- Grant `lambda:InvokeFunction` scoped to the Inventory Lambda ARN. No direct Inventory table permissions. Give Scheduler permission to invoke only its target function and API Gateway permission to invoke the Order Management function for the required routes.
- Standard Lambda CloudWatch logging permissions. Order IDs and statuses are logged; do not log credentials or full customer payloads.
- Configure REST proxy routes `POST /orders` and `GET /orders/{orderId}` with `AWS_IAM` authorisation, and Scheduler target input exactly `{"action":"recover_pending_orders"}`.
- The Order Management SDK clients use bounded connection/read timeouts and SDK attempts (DynamoDB: 2s connect, 3s read, 2 total attempts; Inventory invocation: 2s connect, 15s read, 1 total attempt). Configure Order Management timeout at least 120 seconds for scheduled recovery, ensure Inventory timeout/SDK retry settings are aligned, and tune in Task 5. A REST integration timeout can precede Lambda completion; retries must use the same idempotency key. No strict production latency claim is made.
- Configure Order Outbox table partition key `eventId` and its stream in Task 4.5. The exact outbox schema and event mapping are in `event-contract.md`. Task 4.4 implements publication separately; see `outbox-publisher-contract.md`.

See AWS documentation for [Lambda Invoke](https://docs.aws.amazon.com/lambda/latest/api/API_Invoke.html), [DynamoDB transactions](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html) and [transaction IAM permissions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis-iam.html).

## Verification

Offline tests use the real Order Management and Inventory application code with lock-protected transactional fakes, a synchronous Lambda fake and Botocore Stubber. They exercise stable order identity, failure before intent, lost responses, forced concurrent acceptance, durable rejection, recovery pagination, invalid responses and the exact SDK operation shapes. No live DynamoDB condition evaluator, deployed Lambda execution, IAM enforcement or real event publication is tested here.
