# Performance: what was measured

Measured on 2026-12-25 on one desktop (Intel i7-10700F, Windows 11, PostgreSQL 17 in Docker), with
one uvicorn process and the load generator **on the same machine**. The numbers are for comparing
one version with another, not a promise about a server.

## Ordinary endpoints

`uv run python -m scripts.load_api --seconds 4`, a user with 500 invoices:

| Request | 20 connections | p50 / p95 | 100 connections | p50 / p95 |
|---|---|---|---|---|
| liveness (no database) | 568 req/s | 16 / 114 ms | 550 req/s | 139 / 520 ms |
| list, 20 rows | 263 req/s | 73 / 120 ms | 262 req/s | 386 / 1025 ms |
| search | 240 req/s | 77 / 156 ms | 88 req/s | 0.99 / 3.5 s |
| summary | 216 req/s | 83 / 177 ms | 232 req/s | 443 / 1206 ms |
| create | 227 req/s | 77 / 155 ms | 83 req/s | 1.05 / 3.8 s |

- One process tops out at a few hundred requests per second, and more connections only queue: the
  limit is the CPU of a single Python process, then the 15 database connections
  (`DB_POOL_SIZE` + `DB_MAX_OVERFLOW`). Nothing failed at 100 connections; it got slower.
- The next step, if it were ever needed, is more uvicorn workers. The in-memory limits (flood limit,
  model calls in flight) are per process, so they would have to be divided or moved to the database.

## Extraction

`uv run python -m scripts.load_extraction --requests 200 --delay 1.0` (a fake model that takes 1 s):

| Cap on calls in flight | Total | Stored | Refused (503, `Retry-After`) |
|---|---|---|---|
| 1000 | 3.0 s (200 s one by one) | 200 | 0 |
| 50 | 2.2 s | 50 | 150 |

Waiting for the model holds neither a thread nor a database connection. The default cap is 20 per
process (`LLM_MAX_CONCURRENT_CALLS`).

## Database plans

`uv run python -m scripts.explain_queries` fills a scratch database (200 users, 120 000 invoices, one
user with 20 000) and explains the application's own queries.

| Query, user with 20 000 invoices | Pages read | Time |
|---|---|---|
| list by date, before the index | 2006 | 5.8 ms |
| list by date, with `(user_id, issue_date, id)` | 23 | < 0.1 ms |
| search | 2028 | 12 ms |
| summary (three statements) | 2006 each | 11 to 19 ms |
| summary, the tax by rate | 3558 | 32 ms |
| possible duplicates | 6032 | 169 ms |

With 240 000 tax lines, reading those of a page of invoices is one more statement of 0.1 ms. The tax by
rate of the summary reads the whole table of lines, for any user (25 ms with 500 invoices): with this
much data PostgreSQL finds it cheaper than looking each invoice up by the primary key.

The index was added because the list is what every visit loads, and pages read are what a small hosted
database with a cold cache pays for. The others were left alone: an index would cost every write to save
milliseconds that only an account far bigger than expected would notice.
