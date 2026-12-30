resource "aws_cloudwatch_event_bus" "domain" {
  name = local.names.event_bus
}

resource "aws_cloudwatch_event_rule" "order_placed" {
  name           = "${var.project_prefix}-order-placed"
  description    = "Route accepted-order domain events to the verification queue"
  event_bus_name = aws_cloudwatch_event_bus.domain.name

  event_pattern = jsonencode({
    source        = ["lankafresh.order"]
    "detail-type" = ["OrderPlaced"]
    account       = [var.expected_account_id]
  })
}

resource "aws_cloudwatch_event_target" "verification" {
  event_bus_name = aws_cloudwatch_event_bus.domain.name
  rule           = aws_cloudwatch_event_rule.order_placed.name
  target_id      = "verification-queue"
  arn            = aws_sqs_queue.events["verification"].arn

  dead_letter_config {
    arn = aws_sqs_queue.events["delivery_dlq"].arn
  }

  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 3
  }

  # Resource policies grant EventBridge SendMessage on both queues.
  depends_on = [aws_sqs_queue_policy.eventbridge]
}

resource "aws_lambda_event_source_mapping" "outbox" {
  event_source_arn              = aws_dynamodb_table.context["outbox"].stream_arn
  function_name                 = aws_lambda_function.context["outbox_publisher"].arn
  starting_position             = "TRIM_HORIZON"
  batch_size                    = 5
  maximum_retry_attempts        = 3
  maximum_record_age_in_seconds = 3600
  parallelization_factor        = 1
  function_response_types       = ["ReportBatchItemFailures"]
  enabled                       = true

  filter_criteria {
    filter {
      pattern = jsonencode({ eventName = ["INSERT"] })
    }
  }

  # Route must be ready before any publisher can submit events.
  depends_on = [aws_iam_role_policy.lambda, aws_cloudwatch_event_target.verification]
}
