# Running it: deploy, watch, and what to do when something breaks

## How a change reaches the demo

1. A commit lands on `main`. GitHub Actions runs the tests, the linters, the type checker, the
   migrations, a `docker compose up`, the browser smoke test and the security scans.
2. Render waits for those checks (`autoDeployTrigger: checksPass`) and builds the image. That holds
   for a service that follows the Blueprint. One made by hand ignores `render.yaml`: in its panel, set
   *Auto-Deploy* to *After CI Checks Pass* and add the variables of the file. If the deployment of a
   commit starts before its checks end, it is the second case.
3. The container's entrypoint runs `alembic upgrade head` and then starts uvicorn. If a migration
   fails the container does not start, and Render keeps the previous version serving.
4. Look at `/api/v1/health/ready` (it asks the database) and open the page once.

Settings live in the Render dashboard; `render.yaml` lists them without the secrets. Every setting
has its default and its reason in `src/invoice_api/config.py`; `.env.example` is the short version.

## Going back

- **Code**: in Render, *Events → Rollback* to the previous deploy, then `git revert` the commit, or
  the next push brings the problem back.
- **Schema**: every migration has a tested `downgrade`. Prefer a new migration that repairs; use
  `alembic downgrade -1` only if the new version stored nothing worth keeping. The previous code must
  still work with the new schema, so add columns first and remove them one release later.

## What to look at

| Question | Where |
|---|---|
| Is it up? Does it reach the database? | `/api/v1/health/live`, `/api/v1/health/ready` |
| What happened to one request? | its `X-Request-ID` header, in the JSON logs |
| Error rate and latency per route | `/api/v1/metrics` with `METRICS_TOKEN` (`invoice_api_http_requests_total`, `invoice_api_http_request_duration_seconds`) |
| Is the page trying to load something it should not? | `invoice_api_csp_violations_total` |
| What does the model cost? | the `llm_calls` table: one row per attempt, failed ones too |

Leave `FASTAPI_OTEL_AUTO_CONFIGURE` unset: FastAPI's traces carry the query string of each request
(what somebody searched for, a supplier's name), which the request log leaves out on purpose.

```sql
-- Spending and failures by day (UTC)
SELECT date_trunc('day', created_at) AS day, outcome, count(*), sum(cost_usd)
FROM llm_calls GROUP BY 1, 2 ORDER BY 1 DESC, 2;
```

Alerts worth having, in this order: `ready` failing for 5 minutes, any `5xx` above 1% for
10 minutes, and spending above half of `GLOBAL_DAILY_BUDGET_USD` before noon.

## When something breaks

**Every extraction answers 503.** The body's `code` says which case it is:

- `extraction_not_configured`: `ANTHROPIC_API_KEY` is missing in that environment.
- `extraction_unavailable`: the budget of the whole service is spent, or too many calls are in
  flight. The logs tell them apart; the budget starts again at 00:00 UTC. Raise
  `GLOBAL_DAILY_BUDGET_USD` only after looking in `llm_calls` for who spent it. Rows with the outcome
  `unfinished` are calls whose result was never written (a restart, a database that did not answer):
  they count at the most they can have cost. A few after a deploy are normal; many are not.

**Extractions answer 502 or 504** (`extraction_provider_error`, `extraction_timeout`). The model
API is failing: check its status page and the key's credit. Everything else keeps working and nothing
is stored halfway.

**Extractions got worse** (more `422`, more flagged for review). Run the eval
(`uv run python -m evals.runner --runs 3`, a few cents) and `uv run python -m evals.history` to
compare it with the last good run before touching the prompt.

**Nobody can sign in, everything is 429.** The login limits count per IP. Behind a proxy that hides
the visitor's address, everyone shares one: see `FORWARDED_ALLOW_IPS` in the README. Waiting
15 minutes clears it; so does deleting the rows of `rate_limit_events`.

**PDFs answer 503 or "took too long to read"** and texts work. Each PDF is read in its own process:
`PDF_MAX_CONCURRENT_PARSES` at once, up to `PDF_PARSE_MEMORY_MB` and `PDF_PARSE_TIMEOUT_SECONDS`
each. On a small machine start with one at a time: it takes 2 or 3 seconds with a tenth of a CPU.

**A user is told that they store too much** (`409`, `storage_limit`). The limits are
`MAX_INVOICES_PER_USER` (the trash counts), `MAX_SUPPLIERS_PER_USER` and `MAX_CATEGORIES_PER_USER`.

**A user has to sign in again in the middle of the day.** A session lasts `SESSION_MAX_AGE_HOURS` (12)
from the sign-in, however often it is renewed.

**A script stopped with a 401.** API keys expire after 90 days unless they were created with another
life. The list in *Account* says which one and when.

**A user says their webhooks stopped.** Changing or resetting the password, or signing out everywhere,
switches them off on purpose, and so do too many failed deliveries in a row. They enable them again in *Account*.

**The database is unreachable** (`database_unavailable`, `ready` fails). The app recovers by itself
when the database comes back; a restart is not needed.

**A migration fails on deploy.** The old version is still serving. Reproduce it locally against a
copy (`scripts/backup_db.py`), fix the migration, push again.

## If a secret leaks

| Secret | Do | Effect |
|---|---|---|
| `ANTHROPIC_API_KEY` | revoke it in the Console, set a new one | extraction pauses for a moment |
| `JWT_SECRET_KEY` | new value there and the old one **not** in `JWT_PREVIOUS_SECRET_KEY`, then the SQL below | everyone signs in again |
| `SECRET_KEY` | new value, then the SQL below | also resets two-factor enrolments, recovery codes and webhook secrets: warn the users first |
| `DATABASE_URL`, `MIGRATION_DATABASE_URL` | change the password of that role in the database, close its open sessions (below), update the setting | a restart |
| a user's API key | the user revokes it in *Account* | that key stops at once |

With a signing key, somebody could have entered any account and left a key or a webhook behind.
A new value does not remove those:

```sql
UPDATE api_keys SET revoked_at = now() WHERE revoked_at IS NULL;
UPDATE webhooks SET disabled_at = now() WHERE disabled_at IS NULL;
```

A new database password does not close the connections that are already open:

```sql
SELECT pg_terminate_backend(pid) FROM pg_stat_activity
WHERE usename = '<the role>' AND pid <> pg_backend_pid();
```

For a planned rotation of the signing key, put the old value in `JWT_PREVIOUS_SECRET_KEY`: open
sessions keep working until they expire, and then it can be removed.

A leaked secret is in the git history for good, even after the commit is removed: always replace it.

## Backups

- Local (Compose): `uv run python scripts/backup_db.py dump backups/invoices.dump`, then
  `... verify backups/invoices.dump`, which restores it into a scratch database and compares the row
  counts. A backup that was never restored does not count.
- Hosted (Neon): point-in-time restore from its dashboard; the free plan keeps a short window, so take
  a `pg_dump` before a risky migration.

## Data kept, and for how long

Invoice texts and files are never stored. Deleted invoices stay `TRASH_RETENTION_DAYS` (30) in the
trash; the log of model calls `LLM_CALLS_RETENTION_DAYS` (90); the id of a session that was signed out,
twice the life of a token (an hour); of the API keys that no longer work, the last 100; deleting an account removes all its
data and leaves only anonymous spending rows.
