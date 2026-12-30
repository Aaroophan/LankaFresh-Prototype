locals {
  queue_names = {
    verification = local.names.verification_queue
    delivery_dlq = local.names.delivery_dlq
  }
}

resource "aws_sqs_queue" "events" {
  for_each                   = local.queue_names
  name                       = each.value
  fifo_queue                 = false
  sqs_managed_sse_enabled    = true
  message_retention_seconds  = 604800
  visibility_timeout_seconds = 30
  receive_wait_time_seconds  = 10
}

# The delivery DLQ is an EventBridge target-failure destination, not a
# redrive policy for consumers of the verification queue.
resource "aws_sqs_queue_policy" "eventbridge" {
  for_each  = local.queue_names
  queue_url = aws_sqs_queue.events[each.key].url

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AllowOnlyOrderPlacedRule"
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sqs:SendMessage"
      Resource  = aws_sqs_queue.events[each.key].arn
      Condition = {
        ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.order_placed.arn }
      }
    }]
  })
}
