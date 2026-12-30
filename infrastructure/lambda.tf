locals {
  lambda_names = {
    order_management = local.names.order_management
    inventory        = local.names.inventory
    outbox_publisher = local.names.outbox_publisher
  }

  lambda_timeouts = {
    order_management = 120
    inventory        = 12
    outbox_publisher = 90
  }

  lambda_environment = {
    order_management = {
      ORDERS_TABLE_NAME       = aws_dynamodb_table.context["orders"].name
      OUTBOX_TABLE_NAME       = aws_dynamodb_table.context["outbox"].name
      INVENTORY_FUNCTION_NAME = local.names.inventory
    }
    inventory = {
      INVENTORY_TABLE_NAME = aws_dynamodb_table.context["inventory"].name
    }
    outbox_publisher = {
      OUTBOX_TABLE_NAME = aws_dynamodb_table.context["outbox"].name
      EVENT_BUS_NAME    = aws_cloudwatch_event_bus.domain.name
    }
  }
}

resource "aws_lambda_function" "context" {
  for_each      = local.lambda_names
  function_name = each.value
  role          = aws_iam_role.lambda[each.key].arn
  runtime       = local.lambda_runtime
  handler       = "${each.key}.handler.lambda_handler"
  architectures = ["x86_64"]
  memory_size   = 128
  timeout       = local.lambda_timeouts[each.key]

  filename         = "${local.package_dir}/${each.key}.zip"
  source_code_hash = try(filebase64sha256("${local.package_dir}/${each.key}.zip"), null)

  environment {
    variables = local.lambda_environment[each.key]
  }

  # Log groups and scoped role policies must exist before any invocation.
  depends_on = [aws_iam_role_policy.lambda, aws_cloudwatch_log_group.lambda]

  lifecycle {
    precondition {
      condition = try(
        local.package_manifest.version == 1 &&
        local.package_manifest.packages[each.key].sha256 == filesha256("${local.package_dir}/${each.key}.zip") &&
        tomap(local.package_manifest.packages[each.key].sources) == tomap(local.source_hashes[each.key]),
        false
      )
      error_message = "Missing or stale Lambda ZIP/manifest. Run python scripts/package_lambdas.py from the project root before planning."
    }
  }
}

# Scheduler uses asynchronous Lambda invocation. Limit its additional retries;
# the next scheduled pass recovers remaining durable work.
resource "aws_lambda_function_event_invoke_config" "recovery" {
  for_each = toset(["order_management", "outbox_publisher"])

  function_name                = aws_lambda_function.context[each.key].function_name
  maximum_event_age_in_seconds = 300
  maximum_retry_attempts       = 0
}
