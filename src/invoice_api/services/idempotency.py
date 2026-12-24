"""The same input twice must not cost twice.

An extraction is remembered by a hash of what was sent (never the text or the file), kept
on the invoice it produced. Sending the same text again, a double click or a client that
retried after a timeout, answers with that invoice without calling the model.
"""

import hashlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import Invoice


def text_hash(text: str) -> str:
    """Whitespace does not change the invoice, so it does not change the hash."""
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def file_hash(data: bytes) -> str:
    # Prefixed so a file can never collide with a text that happens to be its bytes.
    return hashlib.sha256(b"file:" + data).hexdigest()


async def find_previous(db: AsyncSession, user_id: int, source_hash: str) -> Invoice | None:
    return await db.scalar(
        select(Invoice)
        .where(Invoice.user_id == user_id, Invoice.source_hash == source_hash)
        .order_by(Invoice.id)
        .limit(1)
    )
