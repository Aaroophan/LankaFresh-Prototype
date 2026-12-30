# Infrastructure contract — Task 4.5

## Scope and deployment status

Defines the submitted prototype slice, not the complete production architecture. All resources below are Terraform definitions only, in the verified project region `ap-south-1`. Nothing has been deployed. Use synthetic data and the Free Plan only; a USD 5 credit-use ceiling is a planning target, not an enforced billing cap. No new Terraform provider or paid-plan upgrade is required.

The existing order, inventory and event contracts remain unchanged. Account and quota restrictions must be checked in Task 5. `expected_account_id` is a required private variable for real plans and is enforced by the AWS provider; it is not embedded in source. The temporary `lanka-fresh-terraform` credential-process profile remains the default.

## Managed resources

| Resource | Instances | Configuration |
|---|---:|---|
| DynamoDB tables | 3 | PAY_PER_REQUEST; string keys `orderId`, `pk`, `eventId`; no TTL or paid PITR; default AWS-owned encryption |
| Lambda functions | 3 | Python 3.14, x86_64, 128 MiB, separate ZIP and role per context |
| Lambda async invoke configurations | 2 | Recovery functions; max age 300s, zero additional Lambda async retries |
| Lambda stream event source mapping | 1 | Outbox KEYS_ONLY, TRIM_HORIZON, INSERT filter, batch 5, 3 retries, record age 3600s, ReportBatchItemFailures |
| API Gateway REST API | 1 | Regional |
| API Gateway resources/methods/integrations | 2 each | POST /orders, GET /orders/{orderId}; AWS_IAM and AWS_PROXY |
| API Gateway deployment/stage/settings | 1 each | Stage demo; throttling target 5 requests/s, burst 10; no body tracing |
| Lambda API resource permissions | 2 | Exact stage/method/path patterns and account |
| EventBridge custom event bus / rule / target | 1 each | lankafresh.order / OrderPlaced / verification SQS queue |
| SQS queues and resource policies | 2 each | Standard queues; 7-day retention, SSE-SQS; scoped rule SendMessage |
| Scheduler group / schedules | 1 / 2 | Dedicated group, enabled, rate(5 minutes), exact recovery inputs |
| IAM execution roles / inline policies | 4 each | Three Lambda roles, one recovery-only scheduler role |
| CloudWatch Lambda log groups | 3 | 7-day retention, pre-created; no API execution logging or additional alarms |

The dedicated Scheduler group is an additional small resource used to scope Scheduler role trust to this prototype. The SQS delivery DLQ is the **EventBridge target** failure destination, not a consumer redrive queue and not a replacement for durable outbox recovery. Stream records that exhaust retries remain recoverable via the outbox table. Published records are retained throughout the demonstration.

## Runtime and packaging

| Context | Handler | Timeout | Environment variables |
|---|---|---:|---|
| Order Management | order_management.handler.lambda_handler | 120s | ORDERS_TABLE_NAME, OUTBOX_TABLE_NAME, INVENTORY_FUNCTION_NAME |
| Inventory | inventory.handler.lambda_handler | 12s | INVENTORY_TABLE_NAME |
| Outbox Publisher | outbox_publisher.handler.lambda_handler | 90s | OUTBOX_TABLE_NAME, EVENT_BUS_NAME |

`package_lambdas.py` creates `build/lambdas/<package>.zip` and `manifest.json`; the archives have Python modules at the ZIP root (`<package>/`, `lanka_fresh_common/`), never another domain's code. All application dependencies besides runtime-provided Boto3/Botocore are standard-library modules. The script validates required files, uses sorted file names/fixed metadata, and writes hashes for each source and each ZIP. Terraform uses `source_code_hash` and a lifecycle precondition to fail on stale/missing artifacts. Keep planned artifacts unchanged between saved plan and apply. Verify Lambda's runtime-included SDK during Task 5.

The Inventory handler now bounds SDK connection/read timeouts to 1s/2s and disables additional SDK retries (one total SDK attempt); repository-level retries remain unchanged. The 12s Lambda timeout is shorter than Order Management's 15s invocation read timeout. Four application attempts are a maximum, not guaranteed within every invocation: timeouts or cold starts can still leave an uncertain result, which is recoverable using the same durable order ID. The REST integration timeout is 29s, and Order Management can outlive it; replay with the same idempotency key. The Publisher's 90s timeout stays below its 120s claim lease.

## IAM boundaries

| Role | Scoped access |
|---|---|
| Order Management | GetItem, PutItem, UpdateItem, Scan on Orders; PutItem on Order Outbox; InvokeFunction on the exact Inventory function |
| Inventory | GetItem, PutItem, UpdateItem, ConditionCheckItem on Inventory only |
| Publisher | GetItem, UpdateItem, Scan on Outbox; DescribeStream, GetRecords, GetShardIterator on its stream; region-scoped ListStreams; PutEvents, DescribeEventBus on custom bus |
| Scheduler | InvokeFunction on the two recovery functions; trust restricted by source account and dedicated schedule group ARN |

Each Lambda receives CreateLogStream and PutLogEvents on its own precreated log group. No broad administrator grants or direct cross-context stock writes. `dynamodb:ListStreams` is the single resource-wildcard application permission because AWS's service authorization reference does not list resource-level authorization for it; restrict the requested region. DynamoDB transactional operations use the underlying item-level actions. Scheduler invokes via its execution role; no public recovery routes. API Gateway invokes Order Management via stage/method-specific resource permissions. EventBridge sends to queues using resource policies restricted to the OrderPlaced rule ARN.

The deployment principal must have separate permissions to create/manage the defined resources, pass the new workload roles and run the demo. The managed AWS account role is not edited; roles are new named prototype roles. IAM policy generation is not proof that Free Plan project policies allow their creation. Do not bypass project restrictions or broaden the policies to fix an access error.

## Application wiring and failure boundaries

- API Gateway forwards the two signed methods as REST proxy events; there is no public inventory mutation or recovery route.
- The outbox stream mapping filters on metadata `eventName = INSERT` with KEYS_ONLY. The publisher independently checks the operation, so updates cannot create a publication feedback loop. Confirm actual filter behavior and partial checkpoint behavior in Task 5.
- The API stage, publisher stream mapping and recovery schedules depend on the event routing target, whose dependencies include both queue policies.
- Scheduler's target JSON is exactly `{"action":"recover_pending_orders"}` or `{"action":"recover_unpublished_events"}`. Flexible windows are off; 2 Scheduler delivery retries and a 300s maximum event age bound delivery attempts. Lambda async retries are disabled for these functions; the next five-minute pass reconciles remaining durable work. These are not strict completion SLAs.
- EventBridge matches the custom source, detail type and verified account. Target retry settings: up to 3 retries / 3600s maximum event age. Successful publication is not equivalent to successful SQS delivery. Inspect the verification queue and target DLQ separately.
- Queue long polling defaults to 10 seconds, visibility timeout to 30 seconds, retention to 604800 seconds. No FIFO or exactly-once semantics.

## Outputs for Task 4.6 client and Task 5 verification

| Terraform output | Shape |
|---|---|
| aws_region | string |
| api_base_url | stage URL string (append `/orders` or `/orders/{orderId}`) |
| lambda_function_names | map keys order_management, inventory, outbox_publisher |
| dynamodb_table_names | map keys orders, inventory, outbox |
| event_bus_name | string |
| verification_queue_url | string |
| delivery_dlq_url | string |
| recovery_schedule_group | string |
| recovery_schedule_names | map keys order_management, outbox_publisher |
| lambda_log_group_names | map keys order_management, inventory, outbox_publisher |

These outputs only exist in Terraform state after deployment. The Task 4.6 client reads the relevant outputs and verifies the region, resource naming and account before connecting. It supports a trusted local `terraform output -json` export as an alternative. See `testing-client.md`. Actual client calls are Task 5. State and ZIPs remain local and ignored by Git.

## Cost and verification limitations

No VPC/NAT, provisioned concurrency, custom KMS key, customer authentication service, separate alerting stack, PITR or production-scale indexes are added. API throttling is best-effort, not a hard spending cap. Do not assume a free account can reserve Lambda concurrency: use default unreserved capacity, check actual quotas before tests, and keep traffic controlled. Review current Free Plan credits and destroy the small prototype after the evidence/recording is captured, using the approved Task 5 cleanup. Keep the account on Free Plan.

Local tests check packages, manifest freshness, source isolation, importability and selected Terraform/application contract strings; they do not evaluate HCL/provider schema, live permissions, account quota or IAM policy enforcement. Terraform fmt/validate with the existing provider lock file are required on Windows. No real plan/apply or AWS requests were executed for Task 4.5.

## Official references

- AWS Lambda runtimes: https://docs.aws.amazon.com/lambda/latest/dg/lambda-python.html
- DynamoDB Streams filtering tutorial: https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Streams.Lambda.Tutorial2.html
- Partial batch failure reporting: https://docs.aws.amazon.com/lambda/latest/dg/services-ddb-batchfailurereporting.html
- DynamoDB IAM actions: https://docs.aws.amazon.com/service-authorization/latest/reference/list_dynamodb.html
- EventBridge SQS and DLQ permissions: https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-use-resource-based.html and https://docs.aws.amazon.com/eventbridge/latest/userguide/eb-rule-dlq.html
- Scheduler role trust: https://docs.aws.amazon.com/scheduler/latest/UserGuide/cross-service-confused-deputy-prevention.html
- AWS project protective policies: https://docs.aws.amazon.com/accounts/latest/reference/scps-and-rcps-for-projects.html
- Terraform AWS provider documentation: https://registry.terraform.io/providers/hashicorp/aws/latest/docs
