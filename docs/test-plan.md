# Test plan — scaffold and future implementation

## Task 4.1 checks

- All three planned Lambda entry point modules import without making AWS calls.
- Required configuration fails explicitly when a variable is missing or blank.
- JSON fingerprints are deterministic for equivalent object key orderings.
- JSON responses follow the REST API proxy response shape.
- Timestamps are UTC ISO 8601.
- Terraform foundation contains no cloud resources.
- Terraform initialization and validation are performed locally after extracting the ZIP.

## Planned acceptance tests

These tests are requirements for subsequent tasks, not results.

| ID | Scenario | Expected result |
|---|---|---|
| T01 | Valid order | HTTP 201 and persisted order |
| T02 | Reserve two units from 100 | Available 98, reserved 2, on-hand 100 |
| T03 | Invalid quantity | HTTP 400; no stock modification |
| T04 | Out-of-stock product | HTTP 409; no OrderPlaced event |
| T05 | Identical replay | Same order and reservation |
| T06 | Conflicting replay | HTTP 409 |
| T07 | Concurrent stock reservations | No overselling |
| T08 | Failure after reservation | Recover order acceptance without a duplicate reservation |
| T09 | Inspect acceptance | Order and outbox committed durably together |
| T10 | Inspect SQS | EventBridge-routed OrderPlaced received |
| T11 | Publication failure | Outbox remains recoverable; subsequent retry succeeds |
| T12 | Retrieve accepted order | HTTP 200 with correct status |
| T13 | Inspect logs | Correlated execution evidence |
| T14 | Unsigned API request | Access denied |
| T15 | Cleanup | Prototype infrastructure removed |

Unit tests accompany each implementation step. Task 4.7 consolidates the local suite; actual deployed integration tests, failure demonstrations and cleanup verification belong to Task 5. No live AWS tests run by default.

## Task 4.2 offline inventory coverage

- Internal input validation and plain Lambda result schema.
- Atomic conditional reservation and on-hand preservation.
- Immutable rejection and successful replay, payload conflicts, concurrent identical and competing requests.
- Transient failures, lost responses, corrupt records, and permission failures remain distinct from definitive stock rejection.
- Botocore Stubber validates low-level operation/request shapes. A lock-protected fake simulates transaction semantics; actual DynamoDB expression evaluation and concurrent AWS invocations are verified in Task 5.
- Seed preview has no network calls; live mode requires account confirmation and uses create-only writes.

## Task 4.3 offline Order Management coverage

- REST proxy request validation, case-insensitive idempotency headers, conflicting headers, invalid JSON and base64 decoding.
- Stable order identity and durable intent before Inventory invocation; immutable terminal replay and conflicting payloads.
- Conditional acceptance and outbox persistence, durable rejection without an event, public GET and HTTP error mapping.
- Synchronous Inventory response identity checks, invocation errors and unknown outcomes; no false stock rejection.
- Forced concurrent acceptance, competing orders, transaction failure and lost responses before and after commits.
- Scheduled pending-order recovery, paginated/empty filtered pages, corrupted record isolation and remaining-time guard.
- Exact SDK request-model checks using Botocore Stubber; no actual AWS calls. Event publication tests remain Task 4.4, real infrastructure verification Task 5.
