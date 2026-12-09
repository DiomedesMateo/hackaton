"""In-memory asyncio.Queue event bus with replay history for live SSE trace streaming."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import AsyncGenerator, Optional

from app.domain.schemas import TraceEvent


class EventBus:
    """Per-review pub/sub bus with event replay and clean stream termination."""

    def __init__(self, *, max_history_per_review: int = 100) -> None:
        self.max_history_per_review = max_history_per_review
        self._history: dict[str, list[TraceEvent]] = defaultdict(list)
        self._subscribers: dict[str, list[asyncio.Queue[Optional[TraceEvent]]]] = defaultdict(list)
        self._closed: set[str] = set()

    def reset(self, review_id: str) -> None:
        """Clear prior history/closed state if a review_id is restarted."""
        self._history.pop(review_id, None)
        self._closed.discard(review_id)

    def is_closed(self, review_id: str) -> bool:
        """Return True if the review stream has been finalized."""
        return review_id in self._closed

    def get_history(self, review_id: str) -> list[TraceEvent]:
        """Return a snapshot of recorded events for a review_id."""
        return list(self._history.get(review_id, []))

    async def publish(self, event: TraceEvent) -> None:
        """Record an event in replay history and broadcast it to all active subscribers."""
        review_id = event.review_id
        self._closed.discard(review_id)

        history = self._history[review_id]
        history.append(event)
        if len(history) > self.max_history_per_review:
            del history[: len(history) - self.max_history_per_review]

        for queue in list(self._subscribers.get(review_id, [])):
            await queue.put(event)

    async def close(self, review_id: str) -> None:
        """Mark a review stream closed and push `None` sentinel to every active subscriber."""
        self._closed.add(review_id)
        for queue in list(self._subscribers.get(review_id, [])):
            await queue.put(None)

    async def subscribe(self, review_id: str) -> AsyncGenerator[TraceEvent, None]:
        """Replay missed events first, then yield live events until stream closure."""
        queue: asyncio.Queue[Optional[TraceEvent]] = asyncio.Queue()
        already_closed = review_id in self._closed
        history_snapshot = list(self._history.get(review_id, []))

        if not already_closed:
            self._subscribers[review_id].append(queue)

        try:
            seen_count = 0
            for past_event in history_snapshot:
                seen_count += 1
                yield past_event

            if already_closed:
                return

            while True:
                event = await queue.get()
                if event is None:
                    break
                if seen_count > 0 and event in history_snapshot:
                    continue
                yield event
        finally:
            subs = self._subscribers.get(review_id)
            if subs and queue in subs:
                subs.remove(queue)
                if not subs:
                    self._subscribers.pop(review_id, None)


event_bus = EventBus()
