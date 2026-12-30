"""One event per PutEvents call; verify the result entry before finalization."""

from typing import Any

from lanka_fresh_common.serialization import canonical_json
from outbox_publisher.models import OutboxEvent


class PublicationRejected(RuntimeError):
    """EventBridge explicitly rejected the single submitted entry."""

    def __init__(self, code: str) -> None:
        super().__init__("EventBridge rejected the entry.")
        self.code = code


class PublicationUncertain(RuntimeError):
    """No reliable publication acknowledgement is available."""


class EventBridgePublisher:
    def __init__(self, client: Any, bus_name: str) -> None:
        if not bus_name:
            raise ValueError("Event bus name is required.")
        self.client = client
        self.bus_name = bus_name
        self._verified = False

    def publish(self, event: OutboxEvent) -> str:
        # PutEvents may return 200 for a nonexistent event bus. Verify the named
        # bus once per invocation; Terraform must also wire the real custom bus.
        if not self._verified:
            description = self.client.describe_event_bus(Name=self.bus_name)
            if description.get("Name") != self.bus_name:
                raise PublicationUncertain("Event bus identity could not be confirmed.")
            self._verified = True
        response = self.client.put_events(Entries=[{
            "EventBusName": self.bus_name, "Source": "lankafresh.order",
            "DetailType": "OrderPlaced", "Detail": canonical_json(event.detail),
        }])
        entries = response.get("Entries")
        count = response.get("FailedEntryCount")
        http = response.get("ResponseMetadata", {}).get("HTTPStatusCode", 200)
        if http != 200 or type(count) is not int or not isinstance(entries, list) or len(entries) != 1:
            raise PublicationUncertain("Malformed EventBridge result.")
        entry = entries[0]
        if not isinstance(entry, dict):
            raise PublicationUncertain("Malformed EventBridge entry.")
        outer_id = entry.get("EventId")
        error = entry.get("ErrorCode")
        if count == 0 and isinstance(outer_id, str) and outer_id.strip() and not (
            "ErrorCode" in entry or "ErrorMessage" in entry
        ):
            return outer_id
        if count == 1 and isinstance(error, str) and error.strip() and "EventId" not in entry:
            raise PublicationRejected(error)
        raise PublicationUncertain("No unambiguous success or rejection.")
