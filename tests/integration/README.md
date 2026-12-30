# Integration tests — reserved for later tasks

Integration tests are not implemented in Task 4.1. Unit tests are the default pytest target and must run without AWS credentials.

The full integration suite will verify the deployed API, inventory, outbox, recovery and independently received EventBridge messages. Live AWS execution belongs to Task 5 and must be explicitly opted into. Use synthetic data only.
