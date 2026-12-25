from fastapi import APIRouter, Response, status
from sqlalchemy import delete, select, update

from invoice_api.dependencies import DbSession, SessionUser
from invoice_api.models import (
    AuditEvent,
    Category,
    Invoice,
    LlmCall,
    OneTimeToken,
    Supplier,
    User,
)
from invoice_api.routers.auth import check_current_password
from invoice_api.schemas.invoice import InvoiceRead
from invoice_api.schemas.user import AuditEventRead, PasswordConfirmation, UserRead

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserRead)
async def read_current_user(user: SessionUser):
    return user


@router.get("/me/audit", response_model=list[AuditEventRead])
async def read_audit_trail(user: SessionUser, db: DbSession):
    """What happened to the account that is worth a look: password changes, two-factor,
    keys, webhooks, sign-ins from a new place. Newest first, the last 200 at most."""
    events = await db.scalars(
        select(AuditEvent).where(AuditEvent.user_id == user.id).order_by(AuditEvent.id.desc())
    )
    return events.all()


@router.get("/me/export")
async def export_my_data(user: SessionUser, db: DbSession):
    """Everything the service holds about the user, as one JSON document (the right of
    access and of portability). Passwords and tokens are not part of it."""
    categories = (
        await db.scalars(
            select(Category).where(Category.user_id == user.id).order_by(Category.id)
        )
    ).all()
    suppliers = (
        await db.scalars(
            select(Supplier).where(Supplier.user_id == user.id).order_by(Supplier.id)
        )
    ).all()
    invoices = (
        await db.scalars(
            select(Invoice).where(Invoice.user_id == user.id).order_by(Invoice.id)
        )
    ).all()
    calls = (
        await db.scalars(
            select(LlmCall).where(LlmCall.user_id == user.id).order_by(LlmCall.id)
        )
    ).all()
    return {
        "user": UserRead.model_validate(user).model_dump(mode="json"),
        "categories": [{"id": c.id, "name": c.name} for c in categories],
        "suppliers": [{"id": s.id, "name": s.name, "tax_id": s.tax_id} for s in suppliers],
        "invoices": [InvoiceRead.model_validate(i).model_dump(mode="json") for i in invoices],
        "extraction_calls": [
            {
                "created_at": c.created_at.isoformat(),
                "model": c.model,
                "outcome": c.outcome,
                "input_tokens": c.input_tokens,
                "output_tokens": c.output_tokens,
                "cost_usd": str(c.cost_usd),
            }
            for c in calls
        ],
    }


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(data: PasswordConfirmation, user: SessionUser, db: DbSession):
    """Delete the account and everything in it, after the password is typed again.

    The model calls stay, without a user: what they cost still counts towards the daily
    budget of the whole service, so deleting an account cannot be used to reset it.
    """
    user_id = user.id
    await check_current_password(db, user, data.password)
    # Invoices first: they point at suppliers and categories.
    await db.execute(delete(Invoice).where(Invoice.user_id == user_id))
    await db.execute(delete(Supplier).where(Supplier.user_id == user_id))
    await db.execute(delete(Category).where(Category.user_id == user_id))
    await db.execute(delete(OneTimeToken).where(OneTimeToken.user_id == user_id))
    await db.execute(update(LlmCall).where(LlmCall.user_id == user_id).values(user_id=None))
    await db.execute(delete(User).where(User.id == user_id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
