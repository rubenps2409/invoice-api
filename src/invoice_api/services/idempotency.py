"""The same input twice must not cost twice.

An extraction is remembered by a hash of what was sent (never the text or the file), kept
on the invoice it produced. Sending the same text again, a double click or a client that
retried after a timeout, answers with that invoice without calling the model.
"""

import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.models import Invoice
from invoice_api.services.concurrency import Slots

# Of the same input, behind the one being served. A person sends two; a loop, hundreds.
_MAX_WAITING = 5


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
        self._slots = Slots(running=1, waiting=_MAX_WAITING)

    @asynccontextmanager
    async def guard(self, user_id: int, source_hash: str) -> AsyncGenerator[None]:
        """`TooManyInFlight` when too many of the same are already in line."""
        async with self._slots.slot((user_id, source_hash)):
            yield

    def __len__(self) -> int:
        return len(self._slots)


single_flight = SingleFlight()
