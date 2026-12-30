# Domain event — OrderPlaced (Task 4.4 publication contract)

Task 4.3 atomically persists the event intent on order acceptance. Task 4.4 implements the EventBridge publisher and publication recovery; the wire envelope is unchanged. No event has yet been published to AWS.

| EventBridge field | Value |
|---|---|
| Event bus | `lanka-fresh-prototype-events` |
| Source | `lankafresh.order` |
| DetailType | `OrderPlaced` |
| Detail | Domain event JSON |
| Target | SQS verification queue |

Example `Detail` payload:

```json
{
  "version": 1,
  "eventId": "evt-order-001-placed",
  "eventType": "OrderPlaced",
  "aggregateId": "ORD-001",
  "correlationId": "demo-order-001",
  "occurredAt": "2026-12-27T12:00:00Z",
  "payload": {
    "orderId": "ORD-001",
    "customerId": "CUST-001",
    "productId": "PROD-001",
    "quantity": 2,
    "reservationId": "RES-001",
    "status": "PENDING_PAYMENT"
  }
}
```

The timestamp and identifiers are examples. A stable domain `eventId` must persist across publication retries; the EventBridge-generated outer event ID is not a substitute. The `OrderPlaced` event represents an accepted order with a confirmed reservation, not an order with confirmed payment.

The outbox record is committed atomically with acceptance and is recoverable until publication succeeds. Its table uses string partition key `eventId`. See the exact persisted schema below. Publication uses at-least-once semantics. SQS receipt is independent evidence of EventBridge routing; it does not imply that any production downstream consumer has completed its processing.

## Persisted outbox record (Task 4.3 → 4.4)

| Field | Value / type |
|---|---|
| eventId | `evt-<orderId>-placed` (stable string key) |
| eventType | `OrderPlaced` |
| schemaVersion | Number `1` (maps to Detail `version`) |
| aggregateId | Order ID |
| aggregateVersion | Number `1` for this first accepted-order event |
| correlationId | Original idempotency key |
| causationId | Original idempotency key (prototype initiating request identity) |
| occurredAt, createdAt | Acceptance UTC timestamp |
| payload | Map with `orderId`, `customerId`, `productId`, integer `quantity`, `reservationId`, `status` |
| status | Initially `PENDING` |
| attemptCount | Initially `0` |
| leaseUntil, leaseToken | Present only during `PUBLISHING`; integer epoch seconds and unique claim token |
| publishedAt, eventBridgeEventId | Present only after a successful EventBridge entry and durable finalization |
| lastErrorCode | Optional definitive rejection code, removed on publication |

Task 4.4 constructs the Detail envelope shown above, normalizes DynamoDB Decimal values to JSON integers, preserves the stored domain event ID and occurrence time, and maps `schemaVersion` to `version`. `aggregateVersion` and `causationId` are additional stored metadata, not required public Detail fields. The publisher owns claim/lease and publication status transitions. Do not overwrite, expire or delete unpublished records; do not create a second event ID on retry.

See `outbox-publisher-contract.md` for conditional state transitions, stream and scheduled invocation contracts, acknowledgement checks and infrastructure requirements. `PUBLISHED` means the publisher recorded a validated `PutEvents` acknowledgement, not SQS receipt. The external EventBridge-generated ID is recorded for correlation only; consumers must deduplicate by Detail `eventId`.
