from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_api.config import settings
from invoice_api.models import LlmCall, User
from invoice_api.models.llm_call import LLM_CALL_COST_SCALE, LLM_CALL_DETAIL_MAX_LENGTH
from invoice_api.services.extraction import Attempt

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


async def record_attempts(
    db: AsyncSession,
    user_id: int,
    attempts: Sequence[Attempt],
    *,
    model: str,
    purpose: str = _PURPOSE_INVOICE_EXTRACTION,
) -> list[LlmCall]:
    """Store one row per attempt and COMMIT.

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
        input_price, output_price = _prices_of(used_model)
        calls.append(
            LlmCall(
                user_id=owner_id,
                purpose=purpose,
                model=used_model,
                outcome=attempt.outcome,
                input_tokens=attempt.input_tokens,
                output_tokens=attempt.output_tokens,
                cost_usd=estimate_cost_usd(
                    attempt.input_tokens,
                    attempt.output_tokens,
                    input_price_per_mtok=input_price,
                    output_price_per_mtok=output_price,
                ),
                latency_ms=attempt.latency_ms,
                detail=attempt.detail[:LLM_CALL_DETAIL_MAX_LENGTH] if attempt.detail else None,
            )
        )
    db.add_all(calls)
    # Old rows are of no use (the budgets look at today only) and are personal data.
    cutoff = datetime.now(UTC) - timedelta(days=settings.LLM_CALLS_RETENTION_DAYS)
    await db.execute(delete(LlmCall).where(LlmCall.created_at < cutoff))
    await db.commit()
    return calls
