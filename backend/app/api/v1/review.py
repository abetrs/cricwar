"""Manual ETL review queue inspection and resolution endpoints."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select

from backend.app.db.metadata_db import ETLReviewItem

router = APIRouter(prefix="/review-queue", tags=["review-queue"])


class ReviewResolveRequest(BaseModel):
    status: Literal["approved", "resolved", "rejected"] = "resolved"
    resolution: dict[str, Any] = {}


@router.get("")
def list_review_items(
    request: Request,
    status: str | None = Query("pending"),
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    """List manual ETL review items filtered by status."""
    session_factory = request.app.state.metadata_session_factory
    with session_factory() as session:
        stmt = select(ETLReviewItem).order_by(ETLReviewItem.created_at.desc()).limit(limit)
        if status:
            stmt = stmt.where(ETLReviewItem.status == status)
        items = session.execute(stmt).scalars().all()
        return {
            "items": [
                {
                    "review_id": it.review_id,
                    "source": it.source,
                    "issue_type": it.issue_type,
                    "severity": it.severity,
                    "reference_key": it.reference_key,
                    "payload": json.loads(it.payload_json),
                    "status": it.status,
                    "resolution": json.loads(it.resolution_json) if it.resolution_json else None,
                    "created_at": it.created_at.isoformat() if it.created_at else None,
                    "resolved_at": it.resolved_at.isoformat() if it.resolved_at else None,
                }
                for it in items
            ]
        }


@router.post("/{review_id}/resolve")
def resolve_review_item(
    review_id: str, body: ReviewResolveRequest, request: Request
) -> dict[str, Any]:
    """Mark a manual review item approved, resolved, or rejected with structured metadata."""
    session_factory = request.app.state.metadata_session_factory
    with session_factory() as session:
        item = session.get(ETLReviewItem, review_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Review item not found: {review_id}")
        item.status = body.status
        item.resolution_json = json.dumps(body.resolution, sort_keys=True)
        item.resolved_at = datetime.now(UTC)
        session.commit()
        return {"review_id": item.review_id, "status": item.status}
