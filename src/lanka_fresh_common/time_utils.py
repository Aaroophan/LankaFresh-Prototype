"""UTC timestamps for persisted records and domain events."""

from datetime import UTC, datetime


def utc_timestamp() -> str:
    """Return an ISO 8601 timestamp in UTC with a Z suffix."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
