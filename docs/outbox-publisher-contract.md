# Outbox Publisher internal contract — Task 4.4

## Scope and ownership

The publisher belongs to the Order Management context and accesses only its Order Outbox table. It does not mutate Orders, Inventory, reservation decisions or the immutable event payload. Task 4.3 commits accepted order state and the initial outbox item in a single transaction. The publisher owns subsequent delivery metadata. Payment and downstream fulfilment are excluded.

- Entry point: `outbox_publisher.handler.lambda_handler`.
- Environment variables: `OUTBOX_TABLE_NAME`, `EVENT_BUS_NAME` (custom bus name, not ARN).
- Table: `lanka-fresh-prototype-order-outbox` by default, string partition key `eventId`.
- Bus: `lanka-fresh-prototype-events` by default; source `lankafresh.order`, detail type `OrderPlaced`.
- Domain event envelope: exactly as specified in `event-contract.md`. `schemaVersion` maps to `version`, quantity becomes a JSON integer, stable `eventId` and `occurredAt` are unchanged.
- Direct scheduled invocation: `{"action":"recover_unpublished_events"}`. No public HTTP route.

## State and failure handling

```mermaid
stateDiagram-v2
    [*] --> PENDING: Atomic acceptance/outbox commit
    PENDING --> PUBLISHING: Conditional claim
    PUBLISHING --> PUBLISHED: Entry acknowledged and token-fenced update
    PUBLISHING --> PENDING: Explicit entry rejection and token-fenced release
    PUBLISHING --> PUBLISHING: Expired lease claimed with new token
```

1. Strongly read the current outbox record; stream images are notifications, not authoritative state. Validate the accepted-order identity, version, payload, timestamps and delivery metadata.
2. Return without sending when already published or when another unexpired claim exists. Claim only an existing pending or expired publishing record with a conditional `UpdateItem`. Set `leaseToken` to a fresh UUID, `leaseUntil` to current epoch seconds + 120, and increment `attemptCount`. Use `ALL_NEW` and verify the claimed record.
3. Verify the configured bus exists via `DescribeEventBus` once per invocation before its first send. Send exactly one entry per `PutEvents` request. This makes each result unambiguously attributable to a domain event.
4. Mark `PUBLISHED` only for a successful response with `FailedEntryCount=0`, one result entry, a nonempty `EventId` and no error fields. Save that external ID as `eventBridgeEventId`, set `publishedAt`, remove lease fields and previous rejection metadata. The update requires the same claim token and `PUBLISHING` state.
5. If the entry explicitly fails (`FailedEntryCount=1`, a nonempty `ErrorCode`, no `EventId`), conditionally release that token to `PENDING` and record `lastErrorCode`. If release fails, the claim is still recoverable on expiry.
6. A missing bus, SDK exception, malformed acknowledgement or failed finalization is not a definitive rejection. Retain the claim until expiry and retry via recovery. A lost claim response never permits a send without a confirmed claim. A lost finalization response may already have committed; the next strongly consistent read establishes that state.
7. Stale workers cannot finalize or release newer claims. The lease does not guarantee exactly-once external delivery. If EventBridge accepts an entry and finalization fails, later recovery may send a duplicate with the identical domain event ID. There is no automatic deletion or TTL, including on published records in this small prototype.

`attemptCount` counts successful claims, not confirmed sends. No unbounded in-process publication loop is used. Persistent failures remain recoverable and require operator review. The bus check is an additional safeguard, not an atomic guarantee against bus deletion between checking and sending. AWS may acknowledge a send to a nonexistent bus, and a successful acknowledgement never proves target delivery. SQS verification remains separate.

## Stream processing

Accept a DynamoDB Streams `Records` envelope. Use `dynamodb.Keys.eventId.S` for INSERT records; ignore MODIFY/REMOVE to avoid publication feedback loops. `KEYS_ONLY` suffices, though `NEW_IMAGE` also works. Re-read each durable event, never trust stale stream data. A duplicate or an unexpired claim is acknowledged without another send because scheduled recovery is mandatory. Failed records return `{"batchItemFailures":[{"itemIdentifier":"<SequenceNumber>"}]}`. The identifier is `dynamodb.SequenceNumber`, not the outer event ID. Missing/invalid sequence numbers fail the invocation. The handler can process other valid records after an individual failure; Lambda can replay from the lowest failed sequence. If time runs low, return the first unprocessed sequence as a failure.

## Scheduled recovery

The five-minute schedule invokes the direct recovery action. The publisher scans the small prototype table for `PENDING` or `PUBLISHING` with `leaseUntil <= now`, projecting event keys only, in pages of up to 25 evaluated items. Empty filtered pages advance pagination. Every candidate goes through the same strongly consistent read and claim path as a stream event. Individual errors are logged and isolated; a scan-level error propagates. The result has `examined`, `published`, `alreadyPublished`, `deferred`, `errors`, `completeScan`. These are observations of one pass, not global totals. There is no persistent scan cursor or production recovery GSI; repeated scans are intentionally suitable only for the small dataset. Neither the stream retention period nor bounded stream retries removes the durable outbox record.

## Task 4.5 infrastructure handoff

| Setting | Required/proposed configuration |
|---|---|
| Lambda runtime / handler | `python3.14` / `outbox_publisher.handler.lambda_handler` |
| ZIP root | `outbox_publisher/` and `lanka_fresh_common/`; no other context package needed |
| Timeout | 90 seconds; keep below 120-second claim lease, with 30-second remaining-time guard |
| SDK timeouts | DynamoDB connect 1s/read 2s, at most 2 total SDK attempts; EventBridge connect 1s/read 3s, 1 total SDK attempt |
| DynamoDB stream | Enabled on Order Outbox; `KEYS_ONLY` is sufficient |
| Event source mapping | `TRIM_HORIZON`, batch size 5, `ReportBatchItemFailures` enabled, bounded retries (3) and record age (3600s), INSERT-only event filter |
| Scheduler | Every five minutes; target input exactly `{"action":"recover_unpublished_events"}` |
| EventBridge | Custom bus name supplied by Terraform resource reference; rule matches source and detail type |
| SQS | Verification queue as rule target; delivery DLQ and queue policies as planned |
| CloudWatch | Seven-day log retention; review publisher errors and recovery summaries |

Publisher IAM: `dynamodb:GetItem`, `dynamodb:UpdateItem`, `dynamodb:Scan` on only the Order Outbox table; `dynamodb:DescribeStream`, `dynamodb:GetRecords`, `dynamodb:GetShardIterator` on its stream ARN and `dynamodb:ListStreams` as required by Lambda's stream integration; `events:PutEvents` and `events:DescribeEventBus` on the exact custom bus ARN; CloudWatch log permissions. Scheduler must be authorised to invoke only its intended Lambda. Do not grant the publisher Orders or Inventory table rights or add a public publication endpoint. Enable `ReportBatchItemFailures` explicitly; returning the shape from code alone is insufficient. The existing rule delivery DLQ is for EventBridge target delivery, not a replacement for durable outbox recovery.

## References and verification boundaries

- [Sending events with PutEvents](https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-putevents.html)
- [DynamoDB UpdateItem](https://docs.aws.amazon.com/amazondynamodb/latest/APIReference/API_UpdateItem.html)
- [DynamoDB Streams partial batch response](https://docs.aws.amazon.com/lambda/latest/dg/services-ddb-batchfailurereporting.html)

Offline tests simulate the specified conditional updates and validate SDK request models. They do not evaluate real DynamoDB conditions, EventBridge service routing, Lambda checkpoints, Scheduler permissions or actual SQS receipt. All these require Task 5 deployment. No AWS resources or live requests are required for Task 4.4.
