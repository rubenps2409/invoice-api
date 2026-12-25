"""The same input twice must not cost twice.

An extraction is remembered by a hash of what was sent (never the text or the file), kept
on the invoice it produced. Sending the same text again, a double click or a client that
retried after a timeout, answers with that invoice without calling the model.
"""

import asyncio
import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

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


class SingleFlight:
    """One extraction at a time per (user, input) in this process.

    Without it, a double click sends the same text twice, both miss the replay check, both
    call the model (paid twice) and one of them ends in a 409. With it the second request
    waits for the first, then finds the stored invoice and replays it. Between several
    processes the unique constraint is still the last line of defence.
    """

    def __init__(self) -> None:
        self._locks: dict[tuple[int, str], tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def guard(self, user_id: int, source_hash: str) -> AsyncGenerator[None]:
        key = (user_id, source_hash)
        lock, users = self._locks.get(key, (asyncio.Lock(), 0))
        self._locks[key] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._locks[key]
            if users == 1:
                del self._locks[key]
            else:
                self._locks[key] = (lock, users - 1)

    def __len__(self) -> int:
        return len(self._locks)


single_flight = SingleFlight()
