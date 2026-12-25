# Invoice API

[![CI](https://github.com/rubenps2409/invoice-api/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/rubenps2409/invoice-api/actions/workflows/ci.yml)

An asynchronous API that reads the text of an invoice, extracts its data with an LLM,
**checks that the numbers add up** before trusting them, and stores the invoice for the
authenticated user.

**Live demo:** <https://invoice-api-cdkh.onrender.com> (web interface) and
<https://invoice-api-cdkh.onrender.com/docs> (interactive API docs)

> The demo runs on a free plan that **goes to sleep after 15 minutes without traffic**.
> The first request after that took **42 seconds** when measured (Render says about a
> minute); the following ones answer in about 0.2 s.

![The web page: the list of invoices with its filters, tags and exports](docs/page-invoices.png)

## The problem

Freelancers and small companies in Spain receive invoices as free text or PDFs and key them
in by hand: supplier, tax id, number, date, base, VAT by rate, income-tax withholding (IRPF), total.
Asking an LLM for those fields is easy. Trusting the answer is not: a model that cannot make
the printed figures add up tends to *recompute* the total and silently drop an amount.

This project is the part after the model call: a contract for what an invoice is, validation
that rejects what does not add up, and the controls a public endpoint that spends money needs.

## What it does

- `POST /api/invoices/extract` turns invoice text into a stored `pending` invoice:
  supplier (matched by tax id, then by name), number, date, taxable base, VAT and its split by
  rate, withholding, total, currency (ISO 4217, required, never assumed) and an optional
  category taken from the user's own categories.
- Every extraction is **validated before anything is saved**: schema, `base + tax - withholding
  = total` within one cent, same sign on all three amounts, and the total must appear in the
  invoice text. Invalid output is sent back to the model once with the reason; after that the
  API answers `422` instead of guessing.
- `POST /api/invoices/extract-file` does the same from a PDF: a PDF with text is read locally
  and checked like pasted text; a scan is read by the model (up to 3 pages) and always flagged for
  review. Encrypted PDFs, long ones and those with scripts or attachments are refused.
- Repeating the same text or file returns the stored invoice for free (`Idempotent-Replay: true`).
  Extractions with weak evidence are stored with `needs_review` and the reasons; confirming or
  correcting them is recorded, which gives a quality figure per field (`/api/usage/quality`).
- Users, suppliers, categories and invoices have normal CRUD endpoints. Every record is
  owned by a user and cannot be read or changed by anyone else (tested).
- Spending is capped **per user and for the whole service, in USD per UTC day**, summed from a
  table that also records failed model calls. Login and registration are rate-limited per
  client IP, with hashed keys.

| Method | Path | |
|---|---|---|
| POST | `/api/auth/register`, `/login`, `/refresh`, `/sign-out`, `/logout` | accounts, JWT with revocable sessions (`/sign-out` ends one, `/logout` all of them) |
| POST | `/api/auth/change-password`, `/forgot-password`, `/reset-password`, `/verify-email` | account lifecycle |
| GET, DELETE | `/api/users/me`, `/api/users/me/export` | profile, data export, account deletion |
| GET | `/api/usage`, `/api/usage/quality`, `/api/features` | own daily spend, extraction quality counts, public settings |
| GET | `/api/health`, `/api/health/live`, `/api/health/ready` | probes |
| GET | `/api/v1/metrics` | Prometheus text; only with `METRICS_TOKEN` set |
| POST | `/api/invoices/extract`, `/api/invoices/extract-file` | extract from text or from a PDF |
| GET | `/api/invoices`, `/api/invoices/summary`, `/api/invoices/export.csv` | search, sort, totals, CSV |
| GET, PATCH, DELETE, POST | `/api/invoices/{id}`, `/{id}/review` | detail, edit, confirm an extraction |
| POST | `/api/invoices/extract-batch` | up to 5 texts, one result each |
| GET | `/api/invoices/export.json`, `/duplicates`, `/tags`, `/{id}/history` | JSON export, likely duplicates, tags in use, change history |
| GET, POST, DELETE | `/api/invoices/trash`, `/trash/{id}/restore`, `/trash/{id}` | deleted invoices, restorable for 30 days |
| GET, POST, DELETE | `/api/api-keys` | personal keys for scripts (read-only or full, 90 days by default); creating one needs the password |
| GET, POST | `/api/auth/2fa`, `/setup`, `/enable`, `/disable`, `/recovery-codes` | two-factor sign-in |
| GET, POST, DELETE | `/api/webhooks`, `/{id}/test`, `/{id}/enable` | signed callbacks on invoice events; creating one needs the password |
| GET | `/api/users/me/audit` | what happened to the account |
| POST, GET, PUT, DELETE | `/api/suppliers`, `/api/categories` (and `/{id}`) | |

### Calling it from a script

```bash
# 1. Sign in once and create a key (it is shown only now, and works for 90 days: ask for
#    "expires_in_days": 365, or null for one that lasts until you revoke it)
TOKEN=$(curl -s -d "username=you@example.com&password=..." https://HOST/api/v1/auth/login | jq -r .access_token)
KEY=$(curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"password":"...","name":"backup script","scope":"read"}' https://HOST/api/v1/api-keys | jq -r .key)

# 2. Use it like a token (a read key can only GET)
curl -H "Authorization: Bearer $KEY" 'https://HOST/api/v1/invoices?status=pending&overdue=true&tag=office'
curl -H "Authorization: Bearer $KEY" https://HOST/api/v1/invoices/export.json -o invoices.json

# Extract a text (a key with scope "full")
curl -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"text":"Factura A-1 ... Total 121,00 EUR"}' https://HOST/api/v1/invoices/extract
```

A webhook call is a `POST` with a JSON body (`event`, `data`) and the header
`X-Webhook-Signature: t=<unix time>,v1=<hex>`, where `hex` is HMAC-SHA256 of `<t>.<body>` with
the secret returned when the webhook was created. Reject calls whose `t` is old.

![The interactive docs: every endpoint except the public ones needs a token](docs/swagger-overview.png)

All paths above are shown without the version: the documented API is under `/api/v1/...`, and
`/api/...` answers the same for older clients. Errors are `{"detail": ..., "code": ...}`: `detail` is
a sentence for people and `code` a stable name for programs (`duplicate_invoice`,
`daily_budget_reached`...). With `Accept: application/problem+json` they are RFC 9457 problem
documents. Lists page with `skip` or with a cursor (`after`, from the `X-Next-Cursor` header). Invoice statuses follow a small state
machine (`cancelled` is final; other moves are `409`).

## Try it

Open the demo, create an account and press **Use a sample** to load a synthetic invoice, or
paste your own text. Through the API instead, register at `/docs`, press **Authorize**, and
send this one to `POST /api/invoices/extract`:

```json
{
  "text": "FACTURA Nº 2026/17\nFecha de emisión: 03/11/2026\n\nProfesional: Marina Vela Ejemplo\nNIF: 12345678Z\n\nCliente: Agencia Demo S.L.\n\nHonorarios por traducción técnica ........ 800,00 EUR\nIVA (21%) ................................ 168,00 EUR\nRetención IRPF (15%) ..................... -120,00 EUR\n\nTOTAL A PAGAR: 848,00 EUR"
}
```

It returns `201` with base `800.00`, tax `168.00`, withholding `120.00` and total `848.00`.

## Web interface

The API ships with a web page (`/`), in English, Spanish, Portuguese and French, light or dark:

- paste an invoice, drop one or several PDFs, or send a batch of texts, and see what was stored;
- search, sort, filter and tag invoices, choose the columns, export CSV or JSON, find possible
  duplicates, restore from the trash;
- open an invoice to edit it, confirm one flagged for review, and see its change history;
- see totals by currency, month (a chart that also reads as a table) and category;
- handle suppliers, categories, webhooks, API keys, two-factor sign-in, password, data export and
  account deletion.

![The summary in the dark theme: totals, a chart by month, the tax rates and the categories](docs/page-summary.png)

It is plain HTML, CSS and JavaScript modules with no build step and no dependencies, served by
the same FastAPI app, so there is no CORS to configure and nothing else to deploy.

- The page never turns text into HTML (supplier names and invoice text are shown as text nodes),
  the server sends a Content-Security-Policy that only allows the page's own files (plus
  `frame-ancestors 'none'`, `nosniff` and other hardening headers), and the token lives in
  `sessionStorage`, so it disappears with the tab. Tests keep these rules.
- It works with the keyboard alone (`?` lists the shortcuts, which can be switched off), and an
  axe-core audit of every section, in both themes, reported no violations.
- CI drives it in a real Chrome (`scripts/e2e_smoke.mjs`, 68 checks): sign-up, two-factor sign-in,
  editing, tax rates, file upload, trash, batch, chart, themes, languages, a phone-sized screen and no console errors.
- The API returns ids, not names, so the page also reads the suppliers and categories lists to
  show names.

## Run it locally

You need Docker, and an Anthropic API key only if you want the extraction to work.

```bash
cp .env.example .env     # then set SECRET_KEY (at least 32 characters) and the passwords
docker compose up --build
```

The API listens on <http://127.0.0.1:8000>: the web page is at `/` and the interactive docs at `/docs`. The container
applies the Alembic migrations before it starts. Without `ANTHROPIC_API_KEY` everything works
except extraction, which answers `503`.

To work on the code instead of running the container: `docker compose up -d db`, then
`uv sync`, `uv run alembic upgrade head` and `uv run fastapi dev`. On Windows, a plain `uvicorn` needs
`--loop asyncio:SelectorEventLoop` because psycopg cannot use the default event loop there.

## Tests and evals

```bash
docker compose up -d db
docker compose exec db createdb -U invoice invoice_test   # once; use the user from your .env
uv run pytest -n 8 --dist worksteal   # about 2,300 tests in half a minute: no network, no API cost
uv run ruff check . && uv run ruff format --check . && uv run ty check src scripts evals tests
```

The suite never calls the model: it swaps the database for a savepoint and the extractor for
a fake. CI runs the same checks on every pull request, plus the migrations and a
`docker compose up` smoke test, and the deploy waits for them to pass.

The quality of the model is measured separately, with a real-model **eval** of 70 synthetic
cases: 59 invoices and 11 documents that must be refused; 10 of them are scanned PDFs.

```bash
uv run python -m evals.runner --runs 3      # needs ANTHROPIC_API_KEY; about $0.06
uv run python -m evals.runner --model claude-sonnet-5-6 --prices 2,10   # compare a model
uv run python -m evals.history              # the last run against the one before
```

| Setup (2026-12-25) | Runs | Invoices fully correct | Refusals | Mean cost per invoice |
|---|---|---|---|---|
| **Claude Haiku 5.5** (the default), 70 cases | 3 | 98.9% (98.3-100%) | 100% | $0.00022 |
| Claude Haiku 5.5, low effort, 57 cases | 3 | 91.7% | 100% | $0.00013 |
| Claude Sonnet 5.6, low effort, 57 cases | 1 | 100% | 100% | $0.0023 |

The two misses in 177 extractions were a year read wrong; every amount and every split by rate was
right. The answers vary: two more rounds of 3 runs on the same day gave 100% and 97.2%, where the
misses were again a year, or a category left empty. The last two rows were measured before the scans and the tax rates were added. The reports
hold case ids, scores, tokens and cost, never invoice text. The tests themselves are checked with
`scripts/mutation_check.py`, which breaks the amount rules on purpose and counts what goes
unnoticed.

## Decisions worth knowing

- **The model is untrusted, and so is the invoice.** The text goes inside delimiters with an
  instruction to treat it as data, and the output is accepted only if it passes every check
  above. A passing schema is not treated as proof of correctness.
- **Money is `Decimal`/`Numeric` end to end.** No floats in anything that is stored or summed.
- **Async from the request to the database.** SQLAlchemy `AsyncSession`, the async Anthropic
  client, and Argon2 hashing in a thread so it does not block the event loop. Measured with a
  fake one-second model in a single process: 400 simultaneous extractions finished in 2.8 s,
  while the earlier threaded version answered 80 of 100 with a `500`. A synthetic benchmark
  (`scripts/load_extraction.py`), not real traffic.
- **The database releases its connection while the model thinks.** The endpoint ends its
  transaction before the call and takes a connection again only to save. A cap on calls in
  flight (`LLM_MAX_CONCURRENT_CALLS`) answers `503` immediately instead of queueing.
- **Limits live in PostgreSQL, not Redis.** Daily budgets and rate-limit events are plain
  tables: one less service to run, and they survive a restart. Failed logins are counted per
  IP+email and per IP, never per email alone, or anyone could lock somebody else out.
- **Per-user data isolation is enforced at the object level**, with a cross-user test for each
  resource.
- **Deployed as a container** on Render (free web service) with a Neon Postgres, from a
  multi-stage image that runs as a non-root user.

## Known limitations

- It extracts and checks arithmetic. It is **not accounting or tax advice**, and it does not
  verify tax rules.
- Advances and unmodelled amounts (such as non-taxable expenses) are refused with `422`
  instead of being stored wrongly. Two taxes on the same base (the Spanish equivalence surcharge,
  or a federal and a state tax) do not fit the split by rate: the invoice is stored without it and
  flagged.
- Extraction is synchronous: a request waits for the model. A scanned PDF costs more tokens and
  cannot be checked against any text, so it is always flagged for review.
- Email (verification, password reset) is off until SMTP is configured; the demo runs without it.
- The browser test covers the main paths in Chrome only; other browsers are not tested. The page
  needs one from 2024 or later (it uses the CSS function `light-dark()`).
- The in-memory flood limiter is per process, and by default the app uses a single database role
  (a row-only role is provided in `docker/db-roles.sql`).
  See `SECURITY.md` for the accepted risks, including that registration reveals a taken email.
- The eval is synthetic and small (70 cases): it catches regressions, it does not promise a
  percentage on real invoices.
- Registration is open. The budgets limit the damage, but enough accounts can use up the daily
  cap and pause extraction for everybody until 00:00 UTC.
- Behind Render's proxy the app sees the proxy's address, not the visitor's, so the login and
  registration limits are shared by all visitors (in the demo, by two or three proxy
  addresses, measured). Trusting `X-Forwarded-For` was tested on the live demo and can be
  forged there, because the platform appends the real IP to whatever the client sends, so it
  stays off. One consequence: a few wrong passwords from anyone can lock a given email out of
  login for 15 minutes. The daily budgets still bound the spending.
- The free plan sleeps when idle, and free tiers can change.

## More documentation

`SECURITY.md` (policy and accepted risks) · `docs/THREAT_MODEL.md` (STRIDE) ·
`docs/ARCHITECTURE.md` (diagrams) · `docs/DECISIONS.md` (why things are the way they are) ·
`docs/OPERATIONS.md` (deploy, watch, incidents) · `docs/PERFORMANCE.md` (measurements) ·
`CHANGELOG.md` · `CONTRIBUTING.md`. Licensed under the MIT license (`LICENSE`).

## Layout

```
src/invoice_api/
  routers/      HTTP: endpoints and status codes
  schemas/      Pydantic contracts and the amount checks
  models/       SQLAlchemy tables
  services/     extraction, invoice creation, budgets, rate limits, concurrency cap
  static/       the web page (HTML, CSS, JavaScript modules)
migrations/     Alembic
evals/          synthetic cases, scoring and the runner
scripts/        demo data, backups, load tests, query plans, mutation check, browser test
tests/
```
