"""Sequenced event fan-out used by HTTP snapshots and the operator WebSocket."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class EventSubscription:
    queue: asyncio.Queue[dict[str, Any]]
    dropped: int = 0


class EventHub:
    def __init__(self, queue_size: int = 1000) -> None:
        self._seq = 0
        self._queue_size = max(10, queue_size)
        self._subscriptions: set[int] = set()
        self._subscription_by_id: dict[int, EventSubscription] = {}
        self._next_id = 1
        self._lock = asyncio.Lock()

    @property
    def sequence(self) -> int:
        return self._seq

    async def publish(self, event_type: str, payload: dict[str, Any]) -> int:
        async with self._lock:
            self._seq += 1
            event = {"type": event_type, "seq": self._seq, "payload": payload}
            for subscription_id in tuple(self._subscriptions):
                subscription = self._subscription_by_id.get(subscription_id)
                if subscription is None:
                    continue
                if subscription.queue.full():
                    try:
                        subscription.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                    subscription.dropped += 1
                try:
                    subscription.queue.put_nowait(event)
                except asyncio.QueueFull:
                    subscription.dropped += 1
            return self._seq

    async def subscribe(self) -> tuple[int, EventSubscription]:
        async with self._lock:
            subscription_id = self._next_id
            self._next_id += 1
            subscription = EventSubscription(asyncio.Queue(self._queue_size))
            self._subscriptions.add(subscription_id)
            self._subscription_by_id[subscription_id] = subscription
            return subscription_id, subscription

    async def unsubscribe(self, subscription_id: int) -> None:
        async with self._lock:
            self._subscriptions.discard(subscription_id)
            self._subscription_by_id.pop(subscription_id, None)
