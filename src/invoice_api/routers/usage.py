from decimal import Decimal

from fastapi import APIRouter
from sqlalchemy import distinct, func, select

from invoice_api.config import settings
from invoice_api.dependencies import CurrentUserId, DbSession
from invoice_api.models import Invoice, InvoiceCorrection, LlmCall
from invoice_api.schemas.usage import QualityRead, UsageRead
from invoice_api.services.usage_limits import usage_today

router = APIRouter(prefix="/usage", tags=["usage"])


@router.get("", response_model=UsageRead)
async def read_usage(db: DbSession, user_id: CurrentUserId):
    """How much of today's extraction budget the user has used."""
    usage = await usage_today(db, user_id)
    budget = settings.USER_DAILY_BUDGET_USD
    return UsageRead(
        period_start=usage.period_start,
        resets_at=usage.resets_at,
        calls=usage.calls,
        estimated_spent_usd=usage.spent_usd,
        budget_usd=budget,
        remaining_usd=max(budget - usage.spent_usd, Decimal(0)),
    )


@router.get("/quality", response_model=QualityRead)
async def read_quality(db: DbSession, user_id: CurrentUserId):
    """How the user's extractions fared: what needed review, and what had to be fixed.

    The fields that are corrected most often show where the model is weakest.
    """
    mine = Invoice.user_id == user_id
    extracted = await db.scalar(
        select(func.count()).select_from(Invoice).where(mine, Invoice.extracted)
    )
    pending = await db.scalar(
        select(func.count()).select_from(Invoice).where(mine, Invoice.needs_review)
    )
    corrected = await db.scalar(
        select(func.count(distinct(InvoiceCorrection.invoice_id)))
        .join(Invoice, Invoice.id == InvoiceCorrection.invoice_id)
        .where(mine)
    )
    confirmed = await db.scalar(
        select(func.count())
        .select_from(Invoice)
        .where(
            mine,
            Invoice.extracted,
            Invoice.reviewed_at.is_not(None),
            ~select(InvoiceCorrection.id)
            .where(InvoiceCorrection.invoice_id == Invoice.id)
            .exists(),
        )
    )
    by_field = (
        await db.execute(
            select(InvoiceCorrection.field, func.count().label("n"))
            .join(Invoice, Invoice.id == InvoiceCorrection.invoice_id)
            .where(mine)
            .group_by(InvoiceCorrection.field)
            .order_by(func.count().desc(), InvoiceCorrection.field)
        )
    ).all()
    reasons = (
        await db.execute(
            select(func.jsonb_array_elements_text(Invoice.review_reasons).label("reason"))
            .where(mine, Invoice.extracted)
            .subquery()
            .select()
        )
    ).scalars()
    reason_counts: dict[str, int] = {}
    for reason in reasons:
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
    outcomes = (
        await db.execute(
            select(LlmCall.outcome, func.count())
            .where(LlmCall.user_id == user_id)
            .group_by(LlmCall.outcome)
            .order_by(LlmCall.outcome)
        )
    ).all()
    latency = await db.scalar(
        select(func.avg(LlmCall.latency_ms)).where(
            LlmCall.user_id == user_id, LlmCall.outcome == "ok"
        )
    )
    return QualityRead(
        extracted_invoices=extracted or 0,
        pending_review=pending or 0,
        confirmed_without_changes=confirmed or 0,
        corrected_invoices=corrected or 0,
        corrections_by_field={field: n for field, n in by_field},
        review_reasons=reason_counts,
        calls_by_outcome={outcome: n for outcome, n in outcomes},
        average_latency_ms=round(latency) if latency is not None else None,
    )
