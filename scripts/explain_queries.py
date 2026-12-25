"""How PostgreSQL runs the invoice queries when there is a lot of data.

    uv run python -m scripts.explain_queries
    uv run python -m scripts.explain_queries --index "user_id, issue_date, id"  # what if

Creates a scratch database (never the real or the test one), fills it with synthetic rows,
runs the application's own queries and prints, for each statement, the time, the pages read
and the scans used. The scratch database is dropped at the end. No model is called.
"""

import argparse
import asyncio
import json
from collections.abc import Awaitable, Callable

from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from invoice_api.config import settings
from invoice_api.models import Base
from invoice_api.services import duplicates, invoice_queries
from invoice_api.services.invoice_queries import InvoiceFilter, SortField, SortOrder

SCRATCH = "invoice_explain_scratch"
USERS = 200
INVOICES_PER_USER = 500
BIG_USER = 1  # this one has many more, to see the worst case
BIG_USER_INVOICES = 20_000

_FILL = f"""
INSERT INTO users (email, hashed_password)
SELECT 'u' || u || '@example.com', 'x' FROM generate_series(1, {USERS}) u;

INSERT INTO suppliers (name, user_id)
SELECT 'Supplier ' || s, u FROM generate_series(1, {USERS}) u, generate_series(1, 20) s;

INSERT INTO invoices (number, user_id, supplier_id, base_amount, tax_amount,
    withholding_amount, total_amount, currency, issue_date, status, created_at)
SELECT 'N-' || n, u, (u - 1) * 20 + 1 + n % 20, n % 900, 0, 0, n % 900, 'EUR',
    DATE '2020-01-01' + (n * 7919) % 2400,
    (ARRAY['pending', 'paid', 'partially_paid'])[1 + n % 3],
    now() - n * interval '1 minute'
FROM generate_series(1, {USERS}) u,
    generate_series(1, CASE WHEN u = {BIG_USER} THEN {BIG_USER_INVOICES}
                       ELSE {INVOICES_PER_USER} END) n
ORDER BY random()  -- rows of one user scattered over the table, as they arrive in real life
"""


def _url(database: str):
    return make_url(settings.DATABASE_URL).set(database=database)


async def _admin(statement: str) -> None:
    engine = create_async_engine(_url("postgres"), isolation_level="AUTOCOMMIT")
    async with engine.connect() as connection:
        await connection.execute(text(statement))
    await engine.dispose()


def _scans(plan: dict) -> list[str]:
    name = plan.get("Index Name") or plan.get("Relation Name")
    own = [f"{plan['Node Type']} on {name}"] if name else []
    return own + [scan for child in plan.get("Plans", []) for scan in _scans(child)]


def _cases(db: AsyncSession) -> dict[str, Callable[[int], Awaitable[object]]]:
    def page(filters=None, *, sort=SortField.ISSUE_DATE, skip=0, after=None):
        return lambda user: invoice_queries.list_page(
            db,
            user,
            filters or InvoiceFilter(),
            sort=sort,
            order=SortOrder.DESC,
            skip=skip,
            limit=20,
            after=after,
        )

    return {
        "first page by date": page(),
        "first page by creation": page(sort=SortField.CREATED_AT),
        "page 20 with skip": page(skip=380),
        "search": page(InvoiceFilter(q="N-49")),
        "overdue": page(InvoiceFilter(overdue=True)),
        "summary": lambda user: invoice_queries.summarize(db, user, InvoiceFilter()),
        "duplicates": lambda user: duplicates.find_pairs(db, user),
    }


async def main(extra_index: str | None) -> None:
    await _admin(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
    await _admin(f'CREATE DATABASE "{SCRATCH}"')
    engine = create_async_engine(_url(SCRATCH))
    seen: list[tuple[str, object]] = []
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
            for statement in _FILL.split(";\n\n"):
                await connection.execute(text(statement))
            if extra_index:
                await connection.execute(
                    text(f"CREATE INDEX candidate ON invoices ({extra_index})")
                )
        await _vacuum(engine)

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def remember(_conn, _cursor, statement, parameters, _context, _many):
            if statement.lstrip().startswith("SELECT"):
                seen.append((statement, parameters))

        async with AsyncSession(engine) as db:
            for user, label in ((2, INVOICES_PER_USER), (BIG_USER, BIG_USER_INVOICES)):
                print(f"\n== a user with {label} invoices ==")
                for name, run in _cases(db).items():
                    seen.clear()
                    await run(user)
                    for statement, parameters in list(seen):
                        await _explain(db, name, statement, parameters)
    finally:
        await engine.dispose()
        await _admin(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')


async def _vacuum(engine) -> None:
    async with engine.connect() as connection:
        autocommit = await connection.execution_options(isolation_level="AUTOCOMMIT")
        await autocommit.execute(text("VACUUM ANALYZE"))


async def _explain(db: AsyncSession, name: str, statement: str, parameters) -> None:
    connection = await db.connection()
    result = await connection.exec_driver_sql(
        f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {statement}", parameters
    )
    raw = result.scalar_one()
    report = (json.loads(raw) if isinstance(raw, str) else raw)[0]
    plan = report["Plan"]
    pages = plan["Shared Hit Blocks"] + plan["Shared Read Blocks"]
    scans = ", ".join(dict.fromkeys(_scans(plan)))
    print(f"{name:<24}{report['Execution Time']:>8.1f} ms {pages:>7} pages  {scans}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", help="columns of an extra index on invoices to try")
    asyncio.run(main(parser.parse_args().index), loop_factory=asyncio.SelectorEventLoop)
