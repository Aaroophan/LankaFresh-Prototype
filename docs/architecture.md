# Prototype architecture — Task 4.6

## Scope and relationship to the target architecture

The CS5213 minimal prototype (assignment Section 3.4) must place an order, reserve stock and publish an order-placed event using at least three cloud services defined as infrastructure as code. This scaffold preserves the proposed Task 3 design and the Phase 2 bounded-context ownership rules. It does not replace the submitted production architecture.

```mermaid
flowchart TD
    Client["IAM-signed Python test client"]
    API["API Gateway REST API"]
    subgraph OM["Order Management context"]
        Order["Order Management Lambda"]
        Orders[("Orders table")]
        Outbox[("Order Outbox table")]
        Publisher["Outbox Publisher Lambda"]
        Order --> Orders
        Order --> Outbox
        Outbox -->|"DynamoDB Streams"| Publisher
    end
    subgraph INV["Inventory context"]
        Inventory["Inventory Lambda"]
        Stock[("Inventory and reservations table")]
        Inventory --> Stock
    end
    Scheduler["EventBridge Scheduler"]
    Bus["EventBridge custom event bus"]
    Queue["SQS verification queue"]
    DLQ["SQS delivery DLQ"]
    Logs["CloudWatch Logs"]
    Client --> API --> Order
    Order -->|"Idempotent reservation request"| Inventory
    Scheduler -->|"Recover pending order intents"| Order
    Scheduler -->|"Recover unpublished events"| Publisher
    Publisher --> Bus --> Queue
    Bus -. "Target delivery failure" .-> DLQ
    Queue -. "Independent verification" .-> Client
    Client -. "Read-only inspection" .-> Orders
    Client -. "Read-only inspection" .-> Stock
    Client -. "Read-only inspection" .-> Outbox
    Order -.-> Logs
    Inventory -.-> Logs
    Publisher -.-> Logs
```

Inventory (4.2), Order Management (4.3) and Outbox Publisher (4.4) application code are implemented, including atomic acceptance/outbox persistence, fenced publication claims and scheduled recovery. Cloud wiring is defined in Terraform (Task 4.5); the signed operator CLI is implemented in Task 4.6. None of the AWS resources is deployed.

## Boundaries and ownership

| Package | Intended responsibility | Data access |
|---|---|---|
| `order_management` | API, intent, reservation coordination, order acceptance, order recovery | Orders and Order Outbox |
| `inventory` | Conditional reservation and replay-safe reservation outcome | Inventory and reservations |
| `outbox_publisher` | Stream-driven and scheduled publication recovery | Order Outbox |
| `lanka_fresh_common` | Small configuration, timestamp, JSON and HTTP helpers | None |

Order Management invokes Inventory through its application interface. It does not directly write inventory records. Inventory cannot directly write orders or outbox records.

Each Lambda is separately packaged with its own code and the common helper package. The entry point format is `<package>.handler.lambda_handler`; `python3.14` is the target runtime. Terraform wiring and scoped IAM policies are implemented; see `infrastructure-contract.md` for deployment configuration and verification boundaries.

## Order lifecycle (steps 1–7 implemented locally; 8 and cloud verification pending)

1. Validate a single-SKU order and idempotency identity.
2. Persist a stable order intent (`PENDING_STOCK`).
3. Request an Inventory-owned reservation using the stable order ID.
4. If Inventory confirms insufficient stock or an unknown product, conditionally record rejection without creating `OrderPlaced`.
5. If the result is ambiguous or the acceptance write fails, keep the intent recoverable. Scheduled recovery invokes the same processing logic for persisted pending intents.
6. On confirmed reservation, atomically accept the order (`PENDING_PAYMENT`) and persist its `OrderPlaced` outbox record.
7. Publish asynchronously using the outbox publisher. Confirm publication only after EventBridge accepts the individual event entry.
8. Independently verify routed events via SQS.

No payment is collected and no stock is physically handed over. A reservation decreases available quantity and increases reserved quantity, without reducing on-hand quantity.

## Reliability requirements

- Inventory must atomically persist a reservation and conditionally update stock; concurrent requests cannot oversell.
- A replay must not create a second reservation or accepted order.
- A failure after reservation but before order acceptance must be recoverable from the order intent.
- The accepted order and its outbox record must be committed in the same Order Management transaction.
- Outbox publication is at-least-once. Stable domain event identifiers support deduplication; exactly-once delivery is not promised.
- Scheduled recovery must handle both pending records and expired claims, independent of the DynamoDB Streams retention period.
- An unpublished outbox record must not be automatically expired.
- API acceptance does not imply downstream event delivery.

## Prototype limitations

Single-SKU orders, a single synthetic stock location, IAM-signed API calls, and an SQS verification queue are intentional simplifications. The subsequent payment/loyalty Saga, POS, ERP, storefronts, customer identity platform, fulfilment and independent `StockReserved` event publication are excluded. These exclusions do not change the production architecture.

See `api-contract.md` for the implemented Lambda-side HTTP interface, `event-contract.md` for the persisted event and publication contract, and `inventory-contract.md`, `order-management-contract.md` and `outbox-publisher-contract.md` for the implemented internal interfaces. A definitive rejection is persisted under the same stable order ID, preventing a later retry from turning a rejected order into a reservation. A new order identity is required after rejection. This is a prototype design refinement; release, handover and the payment Saga remain excluded.
