"""Read-only checks for the one approved Lanka Fresh deployment."""
import json
from typing import Any

from botocore.exceptions import ClientError

PREFIX = "lanka-fresh-prototype"
REGION = "ap-south-1"
PROFILE = "lanka-fresh-terraform"
FUNCTIONS = {"order_management": PREFIX + "-order-management",
             "inventory": PREFIX + "-inventory",
             "outbox_publisher": PREFIX + "-outbox-publisher"}
TABLES = {"orders": (PREFIX + "-orders", "orderId"),
          "inventory": (PREFIX + "-inventory", "pk"),
          "outbox": (PREFIX + "-order-outbox", "eventId")}
QUEUES = {"verification": PREFIX + "-event-verification",
          "delivery_dlq": PREFIX + "-event-delivery-dlq"}
SCHEDULES = {"order_management": (PREFIX + "-order-recovery", "recover_pending_orders"),
             "outbox_publisher": (PREFIX + "-outbox-recovery", "recover_unpublished_events")}
GROUP = PREFIX + "-recovery"
BUS = PREFIX + "-events"
RULE = PREFIX + "-order-placed"
ROLES = {k: v + "-exec" for k, v in FUNCTIONS.items()}
ROLES["scheduler"] = PREFIX + "-scheduler-exec"
API = PREFIX + "-api"


class DeploymentError(RuntimeError):
    """Operator-facing stop condition."""


def require(condition, message):
    if not condition:
        raise DeploymentError(message)


def optional(call, missing, **kwargs):
    """Only documented not-found codes count as absence; denied is not absent."""
    try:
        return call(**kwargs)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in missing:
            return None
        raise


def paged(client, operation, key, **kwargs):
    """Bound inventory discovery; fail closed rather than silently truncating."""
    result = []
    for i, page in enumerate(client.get_paginator(operation).paginate(**kwargs)):
        if i >= 100:
            raise DeploymentError(f"Too many pages during {operation}; inspect manually.")
        result.extend(page.get(key, []))
    return result


def resource_addresses():
    """Exact flat root-module address set, independently checked against IaC."""
    addresses = {
        "aws_api_gateway_rest_api.orders", "aws_api_gateway_resource.orders",
        "aws_api_gateway_resource.order", "aws_api_gateway_deployment.orders",
        "aws_api_gateway_stage.demo", "aws_api_gateway_method_settings.throttling",
        "aws_cloudwatch_event_bus.domain", "aws_cloudwatch_event_rule.order_placed",
        "aws_cloudwatch_event_target.verification", "aws_lambda_event_source_mapping.outbox",
        "aws_scheduler_schedule_group.recovery", "aws_iam_role.scheduler",
        "aws_iam_role_policy.scheduler",
    }
    groups = {
        "aws_dynamodb_table.context": TABLES,
        "aws_lambda_function.context": FUNCTIONS,
        "aws_iam_role.lambda": FUNCTIONS,
        "aws_iam_role_policy.lambda": FUNCTIONS,
        "aws_cloudwatch_log_group.lambda": FUNCTIONS,
        "aws_lambda_function_event_invoke_config.recovery": SCHEDULES,
        "aws_scheduler_schedule.recovery": SCHEDULES,
        "aws_sqs_queue.events": QUEUES,
        "aws_sqs_queue_policy.eventbridge": QUEUES,
        "aws_api_gateway_method.route": ("place_order", "get_order"),
        "aws_api_gateway_integration.route": ("place_order", "get_order"),
        "aws_lambda_permission.api": ("place_order", "get_order"),
    }
    for address, keys in groups.items():
        addresses.update(f'{address}[{json.dumps(key)}]' for key in keys)
    return frozenset(addresses)


class AwsInventory:
    """Exact-name lookups in Mumbai plus the prototype's four global IAM roles."""
    def __init__(self, session, account, config):
        self.account = account
        self.clients = {name: session.client(name, config=config) for name in (
            "lambda", "dynamodb", "sqs", "events", "scheduler", "iam", "logs", "apigateway")}
        self.missing = ("ResourceNotFoundException",)
        self._items = {}

    def discover(self, mapping_id=None, api_id=None):
        c = self.clients
        items = {}
        for key, name in FUNCTIONS.items():
            items["function/" + key] = optional(
                c["lambda"].get_function_configuration, self.missing, FunctionName=name)
            groups = paged(c["logs"], "describe_log_groups", "logGroups",
                           logGroupNamePrefix="/aws/lambda/" + name)
            matches = [g for g in groups if g["logGroupName"] == "/aws/lambda/" + name]
            items["log/" + key] = matches[0] if matches else None
        for key, (name, _) in TABLES.items():
            response = optional(c["dynamodb"].describe_table, self.missing, TableName=name)
            items["table/" + key] = response["Table"] if response is not None else None
        for key, name in QUEUES.items():
            queue = optional(c["sqs"].get_queue_url,
                             ("QueueDoesNotExist", "AWS.SimpleQueueService.NonExistentQueue"),
                             QueueName=name, QueueOwnerAWSAccountId=self.account)
            items["queue/" + key] = queue
        items["bus"] = optional(c["events"].describe_event_bus, self.missing, Name=BUS)
        items["rule"] = (optional(c["events"].describe_rule, self.missing,
                         Name=RULE, EventBusName=BUS) if items["bus"] else None)
        items["schedule-group"] = optional(c["scheduler"].get_schedule_group, self.missing,
                                          Name=GROUP)
        for key, (name, _) in SCHEDULES.items():
            items["schedule/" + key] = optional(c["scheduler"].get_schedule, self.missing,
                                               Name=name, GroupName=GROUP)
        for key, name in ROLES.items():
            items["role/" + key] = optional(c["iam"].get_role, ("NoSuchEntity", "NoSuchEntityException"),
                                            RoleName=name)
        apis = paged(c["apigateway"], "get_rest_apis", "items")
        matches = [a for a in apis if a["name"] == API or a["id"] == api_id]
        items["api"] = matches or None
        if mapping_id:
            items["stream-mapping"] = optional(c["lambda"].get_event_source_mapping,
                                               self.missing, UUID=mapping_id)
        else:
            # On preflight, a function collision already blocks creation. If
            # present, inspect its mappings rather than assume they're absent.
            items["stream-mapping"] = (paged(c["lambda"], "list_event_source_mappings",
                                              "EventSourceMappings",
                                              FunctionName=FUNCTIONS["outbox_publisher"]) or None
                                        if items["function/outbox_publisher"] else None)
        self._items = items
        return items

    def verify(self, ids, code_hashes, resources):
        items = self.discover(ids["mapping_id"], ids["api_id"])
        require(all(v is not None for v in items.values()),
                "One or more expected AWS resources are missing.")
        c = self.clients
        function_arns = {k: f"arn:aws:lambda:{REGION}:{self.account}:function:{v}"
                         for k, v in FUNCTIONS.items()}
        env = {
            "order_management": {"ORDERS_TABLE_NAME": TABLES["orders"][0],
                                 "OUTBOX_TABLE_NAME": TABLES["outbox"][0],
                                 "INVENTORY_FUNCTION_NAME": FUNCTIONS["inventory"]},
            "inventory": {"INVENTORY_TABLE_NAME": TABLES["inventory"][0]},
            "outbox_publisher": {"OUTBOX_TABLE_NAME": TABLES["outbox"][0],
                                 "EVENT_BUS_NAME": BUS},
        }
        for key, timeout in zip(FUNCTIONS, (120, 12, 90)):
            fn = items["function/" + key]
            require(fn.get("FunctionArn") == function_arns[key]
                    and fn.get("State") == "Active" and fn.get("LastUpdateStatus") == "Successful"
                    and fn.get("Runtime") == "python3.14"
                    and fn.get("Handler") == f"{key}.handler.lambda_handler"
                    and fn.get("Architectures") == ["x86_64"]
                    and fn.get("MemorySize") == 128 and fn.get("Timeout") == timeout
                    and fn.get("Role") == f"arn:aws:iam::{self.account}:role/{ROLES[key]}"
                    and fn.get("Environment", {}).get("Variables") == env[key]
                    and fn.get("CodeSha256") == code_hashes[key],
                    f"Lambda configuration or package mismatch: {key}.")
            require(items["log/" + key].get("retentionInDays") == 7,
                    f"Log retention mismatch: {key}.")
        for key, (name, partition) in TABLES.items():
            t = items["table/" + key]
            require(t.get("TableArn") == f"arn:aws:dynamodb:{REGION}:{self.account}:table/{name}"
                    and t.get("TableStatus") == "ACTIVE"
                    and t.get("KeySchema") == [{"AttributeName": partition, "KeyType": "HASH"}]
                    and {"AttributeName": partition, "AttributeType": "S"} in t.get("AttributeDefinitions", [])
                    and t.get("BillingModeSummary", {}).get("BillingMode") == "PAY_PER_REQUEST",
                    f"Table configuration mismatch: {key}.")
            stream = t.get("StreamSpecification", {})
            require(bool(stream.get("StreamEnabled")) == (key == "outbox")
                    and (key != "outbox" or stream.get("StreamViewType") == "KEYS_ONLY"),
                    f"Stream configuration mismatch: {key}.")
        mapping = items["stream-mapping"]
        require(mapping.get("State") == "Enabled"
                and mapping.get("EventSourceArn") == items["table/outbox"]["LatestStreamArn"]
                and mapping.get("FunctionArn") == function_arns["outbox_publisher"]
                and mapping.get("BatchSize") == 5
                and mapping.get("MaximumRetryAttempts") == 3
                and mapping.get("MaximumRecordAgeInSeconds") == 3600
                and "ReportBatchItemFailures" in mapping.get("FunctionResponseTypes", [])
                and any(json.loads(f["Pattern"]) == {"eventName": ["INSERT"]}
                        for f in mapping.get("FilterCriteria", {}).get("Filters", [])),
                "Outbox stream mapping mismatch.")
        queue_arns = {}
        for key, name in QUEUES.items():
            url = items["queue/" + key]["QueueUrl"]
            require(url == f"https://sqs.{REGION}.amazonaws.com/{self.account}/{name}",
                    f"Queue URL mismatch: {key}.")
            attrs = c["sqs"].get_queue_attributes(QueueUrl=url, AttributeNames=[
                "QueueArn", "MessageRetentionPeriod", "VisibilityTimeout",
                "ReceiveMessageWaitTimeSeconds", "SqsManagedSseEnabled", "Policy"])["Attributes"]
            queue_arns[key] = f"arn:aws:sqs:{REGION}:{self.account}:{name}"
            require(attrs.get("QueueArn") == queue_arns[key]
                    and attrs.get("MessageRetentionPeriod") == "604800"
                    and attrs.get("VisibilityTimeout") == "30"
                    and attrs.get("ReceiveMessageWaitTimeSeconds") == "10"
                    and attrs.get("SqsManagedSseEnabled") == "true"
                    and "Policy" in attrs, f"Queue configuration mismatch: {key}.")
            statements = json.loads(attrs["Policy"])["Statement"]
            rule_arn = f"arn:aws:events:{REGION}:{self.account}:rule/{BUS}/{RULE}"
            require(len(statements) == 1 and statements[0]["Effect"] == "Allow"
                    and statements[0]["Principal"] == {"Service": "events.amazonaws.com"}
                    and statements[0]["Action"] in ("sqs:SendMessage", "SQS:SendMessage", ["sqs:SendMessage"])
                    and statements[0]["Resource"] in (queue_arns[key], [queue_arns[key]])
                    and statements[0].get("Condition", {}).get("ArnEquals", {}).get("aws:SourceArn") == rule_arn,
                    f"Queue resource policy mismatch: {key}.")
        require(items["bus"].get("Arn") == f"arn:aws:events:{REGION}:{self.account}:event-bus/{BUS}",
                "Event bus ARN mismatch.")
        rule = items["rule"]
        require(rule.get("State") == "ENABLED" and json.loads(rule["EventPattern"]) ==
                {"source": ["lankafresh.order"], "detail-type": ["OrderPlaced"], "account": [self.account]},
                "Event rule mismatch.")
        targets = paged(c["events"], "list_targets_by_rule", "Targets", Rule=RULE, EventBusName=BUS)
        require(len(targets) == 1 and targets[0].get("Id") == "verification-queue"
                and targets[0].get("Arn") == queue_arns["verification"]
                and targets[0].get("DeadLetterConfig", {}).get("Arn") == queue_arns["delivery_dlq"]
                and targets[0].get("RetryPolicy") == {"MaximumRetryAttempts": 3, "MaximumEventAgeInSeconds": 3600},
                "EventBridge target mismatch.")
        require(items["schedule-group"].get("State") == "ACTIVE", "Scheduler group not active.")
        for key, (_, action) in SCHEDULES.items():
            schedule = items["schedule/" + key]
            target = schedule["Target"]
            require(schedule.get("State") == "ENABLED" and schedule.get("ScheduleExpression") == "rate(5 minutes)"
                    and schedule.get("FlexibleTimeWindow", {}).get("Mode") == "OFF"
                    and target.get("Arn") == function_arns[key]
                    and target.get("RoleArn") == f"arn:aws:iam::{self.account}:role/{ROLES['scheduler']}"
                    and json.loads(target["Input"]) == {"action": action},
                    f"Recovery schedule mismatch: {key}.")
        for key, name in ROLES.items():
            role = items["role/" + key]["Role"]
            policy = "invoke-recovery-functions" if key == "scheduler" else "context-access"
            require(role["Arn"] == f"arn:aws:iam::{self.account}:role/{name}",
                    f"Role identity mismatch: {key}.")
            inline = paged(c["iam"], "list_role_policies", "PolicyNames", RoleName=name)
            attached = paged(c["iam"], "list_attached_role_policies", "AttachedPolicies", RoleName=name)
            require(inline == [policy] and not attached, f"Role policy inventory mismatch: {key}.")
            address = ("aws_iam_role_policy.scheduler" if key == "scheduler"
                       else f'aws_iam_role_policy.lambda["{key}"]')
            remote = c["iam"].get_role_policy(RoleName=name, PolicyName=policy)["PolicyDocument"]
            require(remote == json.loads(resources[address]["policy"]),
                    f"Role inline policy document mismatch: {key}.")
            role_address = "aws_iam_role.scheduler" if key == "scheduler" else f'aws_iam_role.lambda["{key}"]'
            require(role["AssumeRolePolicyDocument"] == json.loads(resources[role_address]["assume_role_policy"]),
                    f"Role trust policy mismatch: {key}.")
        for key in SCHEDULES:
            config = c["lambda"].get_function_event_invoke_config(FunctionName=FUNCTIONS[key])
            require(config.get("MaximumRetryAttempts") == 0 and config.get("MaximumEventAgeInSeconds") == 300,
                    f"Async recovery invocation settings mismatch: {key}.")
        require(len(items["api"]) == 1 and items["api"][0]["id"] == ids["api_id"]
                and "REGIONAL" in items["api"][0]["endpointConfiguration"]["types"],
                "API identity or endpoint mismatch.")
        api = ids["api_id"]
        routes = paged(c["apigateway"], "get_resources", "items", restApiId=api)
        require({r["path"] for r in routes} == {"/", "/orders", "/orders/{orderId}"},
                "Unexpected API resource paths.")
        for path, method in (("/orders", "POST"), ("/orders/{orderId}", "GET")):
            resource = next(r for r in routes if r["path"] == path)
            require(set(resource.get("resourceMethods", {})) == {method},
                    f"Unexpected methods: {path}.")
            m = c["apigateway"].get_method(restApiId=api, resourceId=resource["id"], httpMethod=method)
            integration = m["methodIntegration"]
            require(m.get("authorizationType") == "AWS_IAM" and integration.get("type") == "AWS_PROXY"
                    and integration.get("httpMethod") == "POST" and integration.get("timeoutInMillis") == 29000
                    and integration["uri"].endswith(function_arns["order_management"] + "/invocations"),
                    f"API route configuration mismatch: {path}.")
        require(not next(r for r in routes if r["path"] == "/").get("resourceMethods"),
                "Unexpected public root route.")
        permission_doc = json.loads(c["lambda"].get_policy(
            FunctionName=FUNCTIONS["order_management"])["Policy"])
        statements = {statement["Sid"]: statement for statement in permission_doc["Statement"]}
        require(set(statements) == {"AllowApi-place_order", "AllowApi-get_order"},
                "Unexpected Order Management resource policy statements.")
        for key, verb, path in (("place_order", "POST", "orders"),
                                ("get_order", "GET", "orders/*")):
            stmt = statements["AllowApi-" + key]
            cond = stmt.get("Condition", {})
            require(stmt.get("Principal") == {"Service": "apigateway.amazonaws.com"}
                    and stmt.get("Effect") == "Allow" and stmt.get("Action") == "lambda:InvokeFunction"
                    and stmt.get("Resource") == function_arns["order_management"]
                    and cond.get("StringEquals", {}).get("AWS:SourceAccount") == self.account
                    and cond.get("ArnLike", {}).get("AWS:SourceArn") ==
                    f"arn:aws:execute-api:{REGION}:{self.account}:{api}/demo/{verb}/{path}",
                    f"API invocation permission mismatch: {key}.")
        stage = c["apigateway"].get_stage(restApiId=api, stageName="demo")
        setting = stage.get("methodSettings", {}).get("*/*", {})
        require(setting.get("throttlingRateLimit") == 5 and setting.get("throttlingBurstLimit") == 10,
                "API throttle settings mismatch.")
        return sorted(items)
