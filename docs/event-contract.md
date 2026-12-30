# Planned domain event — OrderPlaced

This is the Task 3 prototype event baseline, to be implemented in Task 4.4. No event has been published by the scaffold.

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

The outbox record is committed atomically with acceptance and is recoverable until publication succeeds. Publication uses at-least-once semantics. SQS receipt is independent evidence of EventBridge routing; it does not imply that any production downstream consumer has completed its processing.
