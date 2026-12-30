# Verification evidence

Task 4.1 contains no AWS deployment evidence.

Later, keep reviewed screenshots and test-result summaries here. Record successful Terraform deployment, API responses, stock records, accepted orders, outbox records, SQS event receipt, recovery tests and cleanup.

Redact account identifiers, personal information, session details and other sensitive metadata from any evidence intended for submission. Never capture or distribute credentials, access keys, session tokens or Terraform state. Store unreviewed local material under `evidence/raw/`, which is excluded from Git.

## Task 4.6 CLI evidence

The client can save a new structured JSON file with `--evidence NAME.json` under `evidence/raw/`. It never overwrites an existing file; preview evidence is explicitly labelled PREVIEW, and is not cloud deployment evidence. Live results can contain synthetic business identifiers, event IDs and internal database records. Review and redact before sharing. Do not capture AWS credentials, full Terraform output/state, signed HTTP headers, queue URLs or SQS receipt handles in submitted material. See `docs/testing-client.md`.
