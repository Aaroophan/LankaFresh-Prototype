# Test plan — Task 4.7 regression and acceptance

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
- Exact SDK request-model checks using Botocore Stubber; no actual AWS calls. Real infrastructure verification remains Task 5.

## Task 4.4 offline Transactional Outbox coverage

- Real Order Management outbox schema mapped to the documented Detail contract; strict validation, integer normalization and stable domain identity.
- Conditional claims, concurrent publisher protection, stale token fencing, explicit rejection and expired lease recovery.
- Missing bus check, one-entry PutEvents response validation, ambiguous transport results, lost claim and finalization responses.
- Stream INSERT notification handling, duplicate replay, ignored MODIFY/REMOVE, partial failures using sequence numbers, remaining-time guard.
- Scheduled recovery, empty filtered pages, corrupt event isolation and scan failures.
- Botocore Stubber checks DynamoDB and EventBridge request shapes. The actual Order Management and Inventory application code produces an accepted event for the publisher in an offline cross-context test. Fakes are not real DynamoDB, EventBridge or SQS.
- Task 5 must verify deployed stream wiring, successful EventBridge routing to SQS, recovery after a controlled publication failure, and IAM policy enforcement.


## Task 4.5 offline infrastructure coverage

- Deterministic isolated ZIP contents, SHA-256 manifest, real handler imports from each archive, stale/missing/corrupted artifact detection, and source/shared-code change handling.
- Targeted static assertions for table keys, runtime/environment variables, route auth and integration type, stream filter and response configuration, queue routing, recovery inputs, and IAM/account-guard invariants.
- Inventory SDK timeout/retry configuration check, with all previous application tests retained.
- The Task 4.1 scaffold resource-absence assertion is replaced by an infrastructure-presence check; tests do not run a real plan or apply.
- Run the packager/check and Terraform fmt/init/validate on Windows; these do not create AWS resources.
- Actual provider acceptance, resource creation permissions, Lambda integration, event delivery, Scheduler recovery and cleanup remain Task 5 evidence requirements.

## Task 4.6 offline API testing client coverage

- Offline preview and stable order/event identity; live opt-in, expected account guard, trusted Terraform output validation, no redirected signed requests.
- Botocore SigV4 signing of the exact JSON bytes and headers using synthetic temporary credentials, signed GET, HTTP business errors, malformed responses and ambiguous transport failures.
- Strongly consistent DynamoDB read shapes; validated order/outbox identity and exact integer conversion.
- Bounded SQS polling and matching the complete domain Detail against the persisted outbox, not merely an outer EventBridge ID; wrong account, region, source, type, payload or identity rejected.
- Evidence export under ignored `evidence/raw/`, exclusive file creation, no receipt handles or raw signed headers.
- Demo success requires order acceptance, matching reservation and stock delta, published outbox and independently observed SQS event. Pending, existing-order and incomplete evidence cases do not report success.
- These tests use mocked HTTP/SDK responses and Botocore Stubber, not deployed services. The comprehensive live acceptance suite remains Task 4.7/Task 5.


## Task 4.7 consolidated verification and traceability

`pytest` remains offline by default (`tests/unit`). Four additional cross-context cases exercise the existing real Order Management, Inventory and Outbox service code through the existing fake AWS boundaries. They test chained acceptance/publication failure and recovery using the same order/event identities, a two-order stock race whose only winner can publish, and invalid/rejected requests that must not publish. The existing 257 cases remain unchanged. The network guard provides synthetic credentials and blocks in-process connections during offline test bodies; no live AWS account is needed.

The opt-in `tests/integration/test_aws_acceptance.py` contains 12 deployed-service acceptance checks. `--lf-live` requires a fresh run ID, a verified account ID and exclusive report file. It is rejected for non-integration selections. Merely collecting the integration folder skips its tests. Execution is deferred to Task 5.

| ID | Offline verification | Task 5 verification |
|---|---|---|
| T01 | Order/client suites | Automated |
| T02 | Inventory/order/client suites | Automated |
| T03 | API validation and cross-context negative case | Automated |
| T04 | Inventory/order and cross-context negative case | Automated |
| T05 | Idempotency and replay cases | Automated |
| T06 | Conflicting payload cases | Automated |
| T07 | Concurrency and cross-context winner-only publication | Automated |
| T08 | Interrupted transition and chained recovery case | Controlled live fault injection (manual gate) |
| T09 | Transaction request shapes, fake atomicity and lost response cases | Automated observation of matching committed records |
| T10 | Publisher/client event matching and delivery simulations | Automated actual SQS receipt and published state |
| T11 | Publication failures, lease recovery and chained recovery case | Controlled live fault injection (manual gate) |
| T12 | API retrieval/client suites | Automated |
| T13 | Logging/configuration and event identity checks | Automated correlated CloudWatch marker check |
| T14 | IAM config, SigV4 signing and client controls | Automated signed positive control + unsigned denial |
| T15 | Deployment boundary/configuration checks only | Reviewed cleanup procedure and resource absence (manual gate) |

### Reproducible execution and evidence

Run the offline command with `--lf-report task-4-7-offline.json`; report files are stored under ignored `evidence/raw/`, never overwritten. Each result includes test identity, phase outcome and duration; the summary distinguishes offline from live, selected tests from unexecuted tests, failures from skips. See `tests/integration/README.md` for exact commands, the seven-POST limit, pristine seed requirements, live permission requirements, controlled fault and cleanup gates. Never label a skip, mock, partial selection, unobserved event or incomplete report as a live pass.

Task 4.7 changes only tests and documentation. Terraform, application code, IAM configuration and dependencies are unchanged. Task 4.8 supplies deployment and cleanup tooling. Actual AWS results remain pending.

## Task 4.8 deployment preparation checks

The 52 new offline tests exercise the exact 42-resource address set, plan
action/variable/drift rejection, credit/account/live gates, state identity
checks, immutable reviewed-plan hashes, state/config/package fingerprints,
name collision checks, one-use application, scoped partial cleanup, exclusive
evidence and independent resource absence/configuration checks. Simulated
Terraform plan and AWS responses exercise the runner; Botocore Stubber
checks real SDK request models for discovery and not-found vs access denied.
They do not prove actual Terraform CLI semantics or AWS availability.
Run the full 313-case regression suite and verify 12 live skips.

T08/T11 procedures and rollback are specified in `operational-runbook.md`.
T15 requires a reviewed scoped destroy plan and actual independent
`verify-cleanup` result plus console and Billing checks. Keep all fifteen
acceptance cases in the Task 5 traceability record, mark unexecuted or blocked
cases honestly. None of these live results has been obtained in Task 4.8.
