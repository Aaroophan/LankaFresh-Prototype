# Inventory internal contract — Task 4.2

## Ownership and scope

Only the Inventory Lambda mutates Inventory records during order processing. The seed script is a separately authorised setup operation. There is no public Inventory API, no access to Order Management tables and no independent `StockReserved` publication in the prototype. Stock release, protection, restocking and handover belong to the production architecture and are excluded here.

## Invocation

Entry point: `inventory.handler.lambda_handler`. Environment variable: `INVENTORY_TABLE_NAME` (set by Task 4.5). Invoke synchronously through Lambda's `RequestResponse` interface:

```json
{
  "action": "reserve",
  "orderId": "ORD-001",
  "productId": "PROD-001",
  "quantity": 2
}
```

IDs use 1–128 ASCII alphanumeric, hyphen or underscore characters and start with an alphanumeric character. Quantity is a positive integer (not a Boolean or float), at most 38 decimal digits, matching DynamoDB number precision. This explicit input restriction is a prototype contract decision. Order Management must validate accordingly before recording its order intent.

Successful response (plain JSON, not an API Gateway proxy response):

```json
{
  "status": "RESERVED",
  "orderId": "ORD-001",
  "productId": "PROD-001",
  "quantity": 2,
  "reservationId": "RES-ORD-001"
}
```

| Status | Code | Meaning / Task 4.3 treatment |
|---|---|---|
| RESERVED | none | Durably reserved; proceed to acceptance/outbox transaction after verifying returned order, product, quantity and reservation identity. |
| REJECTED | INSUFFICIENT_STOCK | Definitive durable decision; record order rejection / HTTP 409. |
| REJECTED | PRODUCT_NOT_FOUND | Definitive durable decision; record order rejection / HTTP 404. |
| CONFLICT | IDEMPOTENCY_CONFLICT | Order ID has an immutable decision for a different payload; never reserve again or overwrite that decision. Treat as integrity/idempotency conflict and reconcile original order. |
| INVALID_REQUEST | INVALID_REQUEST | Invalid internal contract; should have been validated by Order Management. Do not represent this as insufficient stock. |
| RETRYABLE | RESERVATION_UNCERTAIN | Keep order intent recoverable and repeat the identical request later. |
| Lambda FunctionError / timeout / unexpected response | n/a | No reliable decision established; reconcile the same order ID. |

Rejection responses include `orderId`, `productId`, `quantity`, `status` and `code`. Conflict/retryable responses include `orderId`, `status` and `code`. Invalid request includes `status`, `code` and `message`. Only a validated RESERVED or REJECTED response matching the requested order/payload is a definitive decision.

## DynamoDB record design

Table: `lanka-fresh-prototype-inventory` by default, string partition key `pk` (no sort key). One synthetic location `STORE-001`.

| Record | Key | Fields |
|---|---|---|
| Stock | `STOCK#<productId>` | `productId`, `productName`, `locationId`, `onHandQuantity`, `availableQuantity`, `reservedQuantity`, `updatedAt` |
| Reservation decision | `RESERVATION#<orderId>` | `orderId`, `productId`, `quantity`, `requestHash`, `createdAt`, `status`; `reservationId` only when RESERVED; `code` only when REJECTED |

Decision records are immutable for this slice. No TTL is set. An identical request returns the same persisted outcome, including a rejection after stock has changed. A different request with the same order ID conflicts. An order rejected for insufficient stock must be retried as a new order if the customer wants to purchase after replenishment.

Stock must satisfy `availableQuantity + reservedQuantity = onHandQuantity` with nonnegative integer counters. Reservations change available and reserved quantities equally and oppositely; physical stock stays unchanged.

## Atomicity and recovery

1. Strongly read the decision by stable order ID. If it exists, compare its payload and fingerprint and replay its outcome.
2. Strongly read the stock record and validate identity and counters.
3. If enough stock exists, submit `TransactWriteItems` containing a stock `Update` and a decision `Put`. The update requires the observed counters, product and location still match and sufficient availability exists. The put requires that the decision key does not exist.
4. If stock is insufficient (or absent), submit a `ConditionCheck` on the observed stock plus a conditional `Put` of the rejected decision. This makes rejection durable and prevents an acceptance/rejection race for the same order ID.
5. On a conditional race, transaction conflict, transient service failure or ambiguous transport response, retry with bounded jitter and strongly read the decision again. If no reliable decision is established after the bounded attempts, return RETRYABLE. The caller must not cancel an ambiguous order.
6. Unexpected configuration, permission and invalid stored-record errors propagate as Lambda function errors. They are never classified as insufficient stock.

Each transaction targets two distinct items within the same table. See [DynamoDB TransactWriteItems](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_TransactWriteItems.html) and [strongly consistent reads](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html). The prototype does not claim exactly-once network calls; conditional persistence ensures a single stock effect per stable order ID.

## Task 4.5 infrastructure handoff

- Configure `INVENTORY_TABLE_NAME` to the Terraform-managed Inventory table name; runtime `python3.14`.
- Package `inventory/` and `lanka_fresh_common/` at the Lambda ZIP root.
- Grant Inventory Lambda only its own table access: `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:UpdateItem` and `dynamodb:ConditionCheckItem` for the operations within transactions. Standard Lambda logging permissions are separate.
- Grant Order Management `lambda:InvokeFunction` on the Inventory function, not direct stock mutation rights.
- The operator running seed mode in Task 5 needs conditional `PutItem` permission on the Inventory table and verified account identity. No seed writes are performed by Terraform or by the Lambda automatically.
- Configure bounded SDK timeouts/retries and Lambda timeout to allow the four application attempts; tune during Task 5. No deployment or live service permission proof exists yet.

## Local verification

Run `python -m pytest` from the project environment and preview `python scripts/seed_inventory.py`. Tests include a lock-protected fake of these specific transaction shapes and real botocore Stubber request-model checks. They do not execute DynamoDB's real condition-expression evaluator or IAM policies. Actual AWS concurrency, failure recovery, and access verification remain in Task 5.
