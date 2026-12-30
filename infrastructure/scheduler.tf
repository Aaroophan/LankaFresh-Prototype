locals {
  recovery_schedules = {
    order_management = {
      name   = local.names.order_recovery
      action = "recover_pending_orders"
    }
    outbox_publisher = {
      name   = local.names.outbox_recovery
      action = "recover_unpublished_events"
    }
  }
}

resource "aws_scheduler_schedule_group" "recovery" {
  name = "${var.project_prefix}-recovery"
}

resource "aws_scheduler_schedule" "recovery" {
  for_each            = local.recovery_schedules
  name                = each.value.name
  group_name          = aws_scheduler_schedule_group.recovery.name
  schedule_expression = "rate(${var.recovery_interval_minutes} minutes)"
  state               = "ENABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.context[each.key].arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ action = each.value.action })

    retry_policy {
      maximum_event_age_in_seconds = 300
      maximum_retry_attempts       = 2
    }
  }

  depends_on = [
    aws_iam_role_policy.scheduler,
    aws_lambda_function_event_invoke_config.recovery,
    aws_cloudwatch_event_target.verification
  ]
}
