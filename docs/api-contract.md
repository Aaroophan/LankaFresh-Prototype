# Planned API contract — Task 3 baseline

This contract records the agreed prototype interface for use in Task 4.3 and Task 4.6. It is not implemented in Task 4.1.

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

Quantity is a positive integer. The customer and product identifiers are synthetic. The idempotency identity must refer to the same operation across retries; reusing it with different validated request data must be rejected.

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

Example identifiers are illustrative, not a specified identifier algorithm. A successful response is permitted only after confirmed reservation and atomic acceptance/outbox persistence.

## Retrieve order

```http
GET /orders/{orderId}
```

Returns the persisted order state.

## Expected response status codes

| Status | Meaning |
|---|---|
| 201 | New accepted order |
| 200 | Retrieval or successful identical replay |
| 202 | Intent persisted; outcome still being reconciled |
| 400 | Invalid request or missing idempotency key |
| 403 | Request not authorised |
| 404 | Product or order not found |
| 409 | Insufficient stock or conflicting idempotency-key reuse |
| 503 | Temporary processing failure where a reliable response is not possible |

Temporary infrastructure failures must not be reported as insufficient stock.

## Internal interface

Order Management invokes Inventory using a stable order identifier, product identifier and quantity. The specific Lambda invocation envelope, return schema, and failure classification will be finalised in Tasks 4.2–4.3 before wiring the services together.

The API does not expose a public inventory mutation endpoint. Read-only inventory inspection for the demonstration will use a suitably authorised test client.
