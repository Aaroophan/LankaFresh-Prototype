"""Shared stream and recovery publication path with fenced, bounded leases."""

import logging
import time
import uuid
from typing import Callable

from lanka_fresh_common.time_utils import utc_timestamp
from outbox_publisher.eventbridge_client import EventBridgePublisher, PublicationRejected, PublicationUncertain
from outbox_publisher.models import InvalidEvent, PUBLISHED
from outbox_publisher.repository import OutboxRepository

LOGGER = logging.getLogger(__name__)
LOGGER.setLevel(logging.INFO)


class OutboxService:
    def __init__(
        self, repository: OutboxRepository, publisher: EventBridgePublisher,
        clock: Callable[[], float] = time.time, timestamp: Callable[[], str] = utc_timestamp,
        token_factory: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        self.repository = repository
        self.publisher = publisher
        self.clock = clock
        self.timestamp = timestamp
        self.token_factory = token_factory

    def process(self, event_id: str) -> str:
        current = self.repository.get(event_id)
        if current is None:
            raise InvalidEvent("Expected durable outbox record is missing.")
        if current.status == PUBLISHED:
            return "ALREADY_PUBLISHED"
        now = int(self.clock())
        if not current.eligible(now):
            return "DEFERRED"
        token = self.token_factory()
        claimed = self.repository.claim(event_id, token, now)
        if claimed is None:
            current = self.repository.get(event_id)
            if current is not None and current.status == PUBLISHED:
                return "ALREADY_PUBLISHED"
            if current is not None and not current.eligible(int(self.clock())):
                return "DEFERRED"
            raise PublicationUncertain("Claim raced; retry durable record.")
        if claimed.lease_until is None or int(self.clock()) >= claimed.lease_until:
            raise PublicationUncertain("Claim already expired before sending.")
        try:
            outer_id = self.publisher.publish(claimed)
        except PublicationRejected as exc:
            self.repository.release(event_id, token, exc.code)
            LOGGER.warning("outbox_explicit_rejection eventId=%s code=%s", event_id, exc.code)
            raise
        # On ambiguous SDK/response failures, retain the claim until expiry.
        # Do not release if PutEvents succeeded but this state update fails.
        self.repository.mark_published(event_id, token, outer_id, self.timestamp())
        LOGGER.info("outbox_published eventId=%s correlationId=%s attempt=%s",
                    event_id, claimed.detail["correlationId"], claimed.attempt_count)
        return "PUBLISHED"
