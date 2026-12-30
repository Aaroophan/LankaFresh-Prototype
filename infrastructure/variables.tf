variable "aws_region" {
  description = "Verified AWS project region for the Lanka Fresh prototype."
  type        = string
  default     = "ap-south-1"

  validation {
    condition     = var.aws_region == "ap-south-1"
    error_message = "This prototype baseline is pinned to the verified Mumbai project region (ap-south-1)."
  }
}

variable "aws_profile" {
  description = "Local AWS CLI credential-process profile; never an access key."
  type        = string
  default     = "lanka-fresh-terraform"

  validation {
    condition     = length(trimspace(var.aws_profile)) > 0
    error_message = "Provide a non-empty AWS CLI profile name."
  }
}

variable "expected_account_id" {
  description = "Optional 12-digit AWS account ID guard; set privately before Task 5."
  type        = string
  default     = null

  validation {
    condition     = var.expected_account_id == null ? true : can(regex("^[0-9]{12}$", var.expected_account_id))
    error_message = "If supplied, the expected AWS account ID must contain exactly 12 digits."
  }
}

variable "project_prefix" {
  description = "Prefix for prototype AWS resources."
  type        = string
  default     = "lanka-fresh-prototype"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,30}[a-z0-9]$", var.project_prefix))
    error_message = "Use a 4–32 character lowercase alphanumeric and hyphen prefix."
  }
}

variable "log_retention_days" {
  description = "Proposed CloudWatch log retention for the academic prototype."
  type        = number
  default     = 7

  validation {
    condition     = var.log_retention_days == 7
    error_message = "The Task 4.1 cost-control baseline uses seven-day log retention."
  }
}

variable "recovery_interval_minutes" {
  description = "Proposed interval for order and outbox recovery schedules."
  type        = number
  default     = 5

  validation {
    condition     = var.recovery_interval_minutes == 5
    error_message = "The Task 4.1 recovery baseline is five minutes."
  }
}
