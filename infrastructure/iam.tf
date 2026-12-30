resource "aws_iam_role" "lambda" {
  for_each = local.lambda_names
  name     = "${each.value}-exec"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

locals {
  # Only the respective bounded context's resources are writable.
  # A named ARN avoids a dependency cycle between Lambda role policies and
  # the functions; the AWS provider enforces the expected account.
  inventory_function_arn = "arn:aws:lambda:${var.aws_region}:${var.expected_account_id}:function:${local.names.inventory}"

  lambda_permissions = {
    order_management = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:Scan"]
        Resource = aws_dynamodb_table.context["orders"].arn
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem"]
        Resource = aws_dynamodb_table.context["outbox"].arn
      },
      {
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = local.inventory_function_arn
      }
    ]
    inventory = [{
      Effect   = "Allow"
      Action   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:ConditionCheckItem"]
      Resource = aws_dynamodb_table.context["inventory"].arn
    }]
    outbox_publisher = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:Scan"]
        Resource = aws_dynamodb_table.context["outbox"].arn
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:DescribeStream", "dynamodb:GetRecords", "dynamodb:GetShardIterator"]
        Resource = aws_dynamodb_table.context["outbox"].stream_arn
      },
      {
        # ListStreams does not support resource-level authorization.
        Effect   = "Allow"
        Action   = ["dynamodb:ListStreams"]
        Resource = "*"
        Condition = {
          StringEquals = { "aws:RequestedRegion" = var.aws_region }
        }
      },
      {
        Effect   = "Allow"
        Action   = ["events:PutEvents", "events:DescribeEventBus"]
        Resource = aws_cloudwatch_event_bus.domain.arn
      }
    ]
  }
}

resource "aws_iam_role_policy" "lambda" {
  for_each = local.lambda_names
  name     = "context-access"
  role     = aws_iam_role.lambda[each.key].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.lambda[each.key].arn}:log-stream:*"
      }
    ], local.lambda_permissions[each.key])
  })
}

resource "aws_iam_role" "scheduler" {
  name = "${var.project_prefix}-scheduler-exec"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "scheduler.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.expected_account_id }
        ArnEquals    = { "aws:SourceArn" = aws_scheduler_schedule_group.recovery.arn }
      }
    }]
  })
}

resource "aws_iam_role_policy" "scheduler" {
  name = "invoke-recovery-functions"
  role = aws_iam_role.scheduler.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = "lambda:InvokeFunction"
      Resource = [
        aws_lambda_function.context["order_management"].arn,
        aws_lambda_function.context["outbox_publisher"].arn
      ]
    }]
  })
}
