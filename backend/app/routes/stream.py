"""Server-Sent Events (SSE) endpoint streaming live trace progress for an audit review."""

from __future__ import annotations

from typing import AsyncGenerator

from fastapi import APIRouter, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from app.domain.enums import ReviewStatus
from app.domain.schemas import TraceEvent
from app.orchestration import event_bus as bus_module
from app.storage import database as db_module

router = APIRouter(prefix="/api/reviews", tags=["stream"])


@router.get("/{review_id}/stream")
async def stream_review_events(review_id: str, request: Request) -> EventSourceResponse:
    """Stream real-time `TraceEvent` updates for `review_id` via SSE."""
    review = await db_module.db.get_review(review_id)
    has_history = bool(bus_module.event_bus.get_history(review_id))

    if review is None and not has_history:
        raise HTTPException(status_code=404, detail=f"Review '{review_id}' not found.")

    async def event_generator() -> AsyncGenerator[dict[str, str], None]:
        if (
            review is not None
            and review.status in {ReviewStatus.COMPLETED, ReviewStatus.FAILED}
            and not has_history
        ):
            terminal = TraceEvent(
                review_id=review_id,
                stage=review.status,
                message=(
                    f"Audit completed ({review.overall_fidelity_score}/100)."
                    if review.status == ReviewStatus.COMPLETED
                    else f"Audit failed: {review.error or 'Unknown error'}"
                ),
                progress=100 if review.status == ReviewStatus.COMPLETED else 0,
                payload={
                    "overall_fidelity_score": review.overall_fidelity_score,
                    "error": review.error,
                },
            )
            yield {"event": "trace", "data": terminal.model_dump_json()}
            return

        async for event in bus_module.event_bus.subscribe(review_id):
            if await request.is_disconnected():
                break
            yield {"event": "trace", "data": event.model_dump_json()}

    return EventSourceResponse(event_generator())
