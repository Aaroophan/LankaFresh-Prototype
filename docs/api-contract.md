# API contract — Task 4.6 client handoff

This contract is implemented in the Order Management Lambda in Task 4.3. Task 4.5 defines API Gateway and IAM authorisation in Terraform, and Task 4.6 implements the signed operator client. No deployment has occurred. See `testing-client.md`.

## Place order

```http
POST /orders
Content-Type: application/json
Idempotency-Key: demo-order-001
```

The REST API will require AWS IAM / Signature Version 4 authentication.

```json
{
  "customerId": "CUST-001",
  "productId": "PROD-001",
  "quantity": 2
}
```

Quantity is a positive integer of at most 38 digits (not a Boolean or float). Idempotency-Key, customerId and productId use 1–128 ASCII letters, digits, hyphens or underscores, beginning with an alphanumeric character. The JSON object has exactly the three specified properties; the body is limited to 8 KiB. Header names are case-insensitive; conflicting values are rejected. The customer and product identifiers are synthetic. The idempotency key is global to the single trusted academic API; it is not a real customer authentication mechanism. Reusing it with different validated request data returns 409.

Example successful response (HTTP 201):

```json
{
  "orderId": "ORD-001",
  "status": "PENDING_PAYMENT",
  "reservationId": "RES-001",
  "productId": "PROD-001",
  "quantity": 2,
  "message": "Order accepted and stock reserved."
}
```

The actual order ID is `ORD-` followed by `sha256_json(idempotencyKey)` and reservation ID is `RES-<orderId>`. The example is illustrative. A successful response is permitted only after confirmed reservation and atomic acceptance/outbox persistence. Actual responses also contain `customerId`, `createdAt` and `updatedAt`.

## Retrieve order

```http
GET /orders/{orderId}
```

Returns HTTP 200 with persisted public fields for an existing order in any of the three states (`PENDING_STOCK`, `PENDING_PAYMENT`, `REJECTED`). Rejected orders include `rejectionCode`; accepted orders include `reservationId`. Missing orders return 404. Internal `idempotencyKey` and `requestHash` are not returned.

## Expected response status codes

| Status | Meaning |
|---|---|
| 201 | This invocation committed order acceptance |
| 200 | Retrieval or confirmed existing acceptance (including after a lost commit response) |
| 202 | Intent persisted; outcome still being reconciled |
| 400 | Invalid request or missing idempotency key |
| 403 | Request not authorised |
| 404 | Product, order or route not found |
| 409 | Insufficient stock or conflicting idempotency-key reuse |
| 405 | Unsupported HTTP method |
| 503 | Unable to establish a reliable response; retry with the same key |

Temporary infrastructure failures must not be reported as insufficient stock. A POST 202 includes the order ID and pending state; GET it or replay the same key and body. A definitive rejection returns 409 (`INSUFFICIENT_STOCK`) or 404 (`PRODUCT_NOT_FOUND`) with persisted public order fields and a `code`/`message`. The same key replays that rejection even if inventory later changes. Use a new key for a new purchase. A 503 or gateway timeout may have occurred after a commit: do not generate a new key for the retry.

## Internal interface

Order Management invokes Inventory using a stable order identifier, product identifier and quantity. The internal synchronous Lambda envelope, validation and outcomes are implemented in Task 4.2; see `inventory-contract.md`. Task 4.3 preserves that contract, uses the same stable order ID across retries and maps only verified, committed Inventory rejection outcomes to corresponding HTTP business errors after recording rejection. `RETRYABLE`, invocation failures and malformed responses require reconciliation, not stock rejection.

The API does not expose a public inventory mutation endpoint. Read-only inventory inspection for the demonstration will use a suitably authorised test client.
