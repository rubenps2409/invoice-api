from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.models import LlmCall, User
from invoice_api.models.llm_call import LLM_CALL_COST_SCALE, LLM_CALL_DETAIL_MAX_LENGTH
from invoice_api.services.extraction import (
    MAX_OUTPUT_ATTEMPTS,
    Attempt,
    AttemptOutcome,
    most_input_tokens,
)
from invoice_api.services.usage_limits import check_budget

_PER_MILLION = Decimal(1_000_000)
_COST_STEP = Decimal(1).scaleb(-LLM_CALL_COST_SCALE)  # smallest step of the column

_PURPOSE_INVOICE_EXTRACTION = "invoice_extraction"


def _prices_of(model: str) -> tuple[Decimal, Decimal]:
    """Per-million-token prices of the model that answered. Only the fallback has its own."""
    if (
        settings.LLM_FALLBACK_MODEL
        and model == settings.LLM_FALLBACK_MODEL
        and model != settings.LLM_MODEL
        and settings.LLM_FALLBACK_INPUT_PRICE_PER_MTOK is not None
        and settings.LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK is not None
    ):
        return (
            settings.LLM_FALLBACK_INPUT_PRICE_PER_MTOK,
            settings.LLM_FALLBACK_OUTPUT_PRICE_PER_MTOK,
        )
    return settings.LLM_INPUT_PRICE_PER_MTOK, settings.LLM_OUTPUT_PRICE_PER_MTOK


def estimate_cost_usd(
    input_tokens: int,
    output_tokens: int,
    *,
    input_price_per_mtok: Decimal,
    output_price_per_mtok: Decimal,
) -> Decimal:
    cost = (
        Decimal(input_tokens) * input_price_per_mtok
        + Decimal(output_tokens) * output_price_per_mtok
    ) / _PER_MILLION
    return cost.quantize(_COST_STEP, rounding=ROUND_HALF_UP)


def _price(model: str, input_tokens: int, output_tokens: int) -> Decimal:
    input_price, output_price = _prices_of(model)
    return estimate_cost_usd(
        input_tokens,
        output_tokens,
        input_price_per_mtok=input_price,
        output_price_per_mtok=output_price,
    )


def cost_of(attempt: Attempt, model: str) -> Decimal:
    """What the tokens of an attempt cost, at the prices of the model that answered it."""
    return _price(attempt.model or model, attempt.input_tokens, attempt.output_tokens)


@dataclass(frozen=True)
class Reservation:
    """Money set aside for an extraction that is about to call the model."""

    call_id: int
    most_input_tokens: int

    def cost_per_try(self, model: str) -> Decimal:
        """What one try can cost at most. A call that times out may be charged all the same,
        and nobody says how much, so this is what it counts for."""
        return _price(model, self.most_input_tokens, settings.LLM_MAX_OUTPUT_TOKENS)


def _tries_timed_out(attempt: Attempt) -> int:
    """How many tries of the SDK ended with no answer in time. It only says so when the last
    one did, but each of the others lasted as long as the limit."""
    if attempt.outcome == AttemptOutcome.TIMEOUT:
        return settings.LLM_MAX_RETRIES + 1
    waited = int(attempt.latency_ms / 1000 // settings.LLM_TIMEOUT_SECONDS)
    return min(waited, settings.LLM_MAX_RETRIES)


async def reserve_cost(
    db: AsyncSession,
    user_id: int,
    *,
    model: str,
    chars: int = 0,
    pages: int = 0,
    purpose: str = _PURPOSE_INVOICE_EXTRACTION,
) -> Reservation:
    """Check the budgets and set the cost aside, as one step, and COMMIT.

    Extractions at the same time see each other's reservation, so together they cannot go far
    over a budget. If the process dies, or the database is unreachable when the model
    answers, the reservation stays and the money still counts.
    Raises UsageLimitExceeded, reserving nothing, if a budget is spent."""
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended("budget", 0))))
    await check_budget(db, user_id)
    most_tokens = most_input_tokens(chars=chars, pages=pages)
    # The first answer is the main model's; the others, the fallback's if there is one.
    models = [model] + [settings.LLM_FALLBACK_MODEL or model] * (MAX_OUTPUT_ATTEMPTS - 1)
    call = LlmCall(
        user_id=user_id,
        purpose=purpose,
        model=model,
        outcome=AttemptOutcome.UNFINISHED,
        input_tokens=0,
        output_tokens=0,
        cost_usd=sum(
            _price(used, most_tokens, settings.LLM_MAX_OUTPUT_TOKENS) for used in models
        ),
        latency_ms=0,
    )
    db.add(call)
    await db.commit()
    return Reservation(call.id, most_tokens)


async def record_attempts(
    db: AsyncSession,
    user_id: int,
    attempts: Sequence[Attempt],
    *,
    model: str,
    purpose: str = _PURPOSE_INVOICE_EXTRACTION,
    reservation: Reservation | None = None,
) -> list[LlmCall]:
    """Store one row per attempt, in place of the reservation, and COMMIT.

    The commit is deliberate: the tokens were spent whether or not the rest of
    the request succeeds, so this log must survive a later rollback or error.
    """
    # Held until the commit. If the account was deleted while the model worked, the cost
    # still counts for the budget of the whole service, without a user.
    owner_id = await db.scalar(
        select(User.id).where(User.id == user_id).with_for_update(read=True, key_share=True)
    )
    calls = []
    for attempt in attempts:
        used_model = attempt.model or model
        cost = cost_of(attempt, model)
        if reservation is not None:
            cost += reservation.cost_per_try(used_model) * _tries_timed_out(attempt)
        calls.append(
            LlmCall(
                user_id=owner_id,
                purpose=purpose,
                model=used_model,
                outcome=attempt.outcome,
                input_tokens=attempt.input_tokens,
                output_tokens=attempt.output_tokens,
                cost_usd=cost,
                latency_ms=attempt.latency_ms,
                detail=attempt.detail[:LLM_CALL_DETAIL_MAX_LENGTH] if attempt.detail else None,
            )
        )
    db.add_all(calls)
    if reservation is not None:
        await db.execute(delete(LlmCall).where(LlmCall.id == reservation.call_id))
    # Old rows are of no use (the budgets look at today only) and are personal data.
    cutoff = datetime.now(UTC) - timedelta(days=settings.LLM_CALLS_RETENTION_DAYS)
    await db.execute(delete(LlmCall).where(LlmCall.created_at < cutoff))
    await db.commit()
    return calls
