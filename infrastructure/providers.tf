provider "aws" {
  region  = var.aws_region
  profile = var.aws_profile

  # Refuse a real plan or deployment against a different account.
  allowed_account_ids = [var.expected_account_id]

  default_tags {
    tags = local.common_tags
  }
}
