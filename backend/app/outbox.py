"""Transactional outbox publisher for Firestore projections.

Domain writes must insert OutboxEvent in the SAME PostgreSQL transaction.
The worker is intentionally at-least-once; event_id is also written into the
projection so retries are safe when the same event is processed repeatedly.
"""
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from firebase_admin import firestore
from .config import get_settings
from .database import SessionLocal
from .models import OutboxEvent
from .security import initialize_firebase

log = logging.getLogger("kism.outbox")


def _publish_firestore(event: OutboxEvent) -> None:
    if not initialize_firebase():
        raise RuntimeError("Firebase Admin is not configured")
    payload = event.payload
    collection = payload.get("collection")
    document_id = payload.get("document_id")
    data = payload.get("data")
    if not isinstance(collection, str) or not collection or "/" in collection:
        raise ValueError("Invalid Firestore collection in outbox payload")
    if not isinstance(document_id, str) or not document_id or "/" in document_id:
        raise ValueError("Invalid Firestore document id in outbox payload")
    if not isinstance(data, dict):
        raise ValueError("Invalid Firestore document data in outbox payload")
    client = firestore.client()
    projected = {**data, "_lastEventId": str(event.id)}
    if collection == "messages":
        chat_id = data.get("chatId")
        if not isinstance(chat_id, str) or not chat_id or "/" in chat_id:
            raise ValueError("Message projection requires a valid chatId")
        reference = client.collection("chats").document(chat_id).collection("messages").document(document_id)
    else:
        reference = client.collection(collection).document(document_id)
    if data.get("isDeleted") is True:
        reference.delete()
    else:
        reference.set(projected, merge=True)


async def process_one(session: AsyncSession) -> bool:
    result = await session.execute(
        select(OutboxEvent)
        .where(
            OutboxEvent.processed_at.is_(None),
            OutboxEvent.dead_lettered_at.is_(None),
            OutboxEvent.attempts < 12,
            OutboxEvent.next_attempt_at <= datetime.now(timezone.utc),
        )
        .order_by(OutboxEvent.created_at)
        .with_for_update(skip_locked=True)
        .limit(1)
    )
    event = result.scalar_one_or_none()
    if event is None:
        return False
    try:
        await asyncio.to_thread(_publish_firestore, event)
        event.processed_at = datetime.now(timezone.utc)
        event.last_error = None
    except Exception as exc:
        event.attempts += 1
        # Do not store tokens, credentials, or payloads in the error field.
        event.last_error = type(exc).__name__[:200]
        if event.attempts >= 12:
            event.dead_lettered_at = datetime.now(timezone.utc)
        else:
            backoff_seconds = min(2 ** event.attempts, 3600)
            event.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=backoff_seconds)
        log.warning("Outbox event %s failed (attempt %s)", event.id, event.attempts)
    await session.commit()
    return True


async def run_batch(max_events: int = 100) -> int:
    """Drain a bounded batch; suitable for a scheduled Cloud Run Job."""
    processed = 0
    for _ in range(max(1, min(max_events, 1000))):
        async with SessionLocal() as session:
            worked = await process_one(session)
        if not worked:
            break
        processed += 1
    return processed


async def run_worker() -> None:
    delay = max(1, get_settings().sync_poll_seconds)
    while True:
        try:
            async with SessionLocal() as session:
                worked = await process_one(session)
            if not worked:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Outbox worker iteration failed")
            await asyncio.sleep(min(delay * 2, 30))


if __name__ == "__main__":
    import os
    logging.basicConfig(level=logging.INFO)
    if os.getenv("OUTBOX_MODE", "batch").lower() == "continuous":
        asyncio.run(run_worker())
    else:
        count = asyncio.run(run_batch(int(os.getenv("OUTBOX_BATCH_LIMIT", "100"))))
        log.info("Outbox batch complete: %s events", count)
