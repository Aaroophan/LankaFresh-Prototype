"""Read configuration explicitly without performing work at import time."""

import os


def required_env(name: str) -> str:
    """Return a required, non-blank environment variable."""
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value
