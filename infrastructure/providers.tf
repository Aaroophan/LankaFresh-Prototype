provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  # Optionally pin the target AWS account before deployment.
  allowed_account_ids = var.expected_account_id == null ? null : [var.expected_account_id]

  default_tags {
    tags = local.common_tags
  }
}
