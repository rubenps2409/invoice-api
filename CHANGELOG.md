# Changelog

Dates are when the work landed on its branch. Nothing below is released under a version number.

## Unreleased

### A review of the whole project (2026-12-25)
Changes for a client of the API:
- A `422` no longer carries what was sent (`input`, `ctx`), only where the problem is and what it is.
- The account export also has the history of the invoices, the trash, the API keys, the webhooks and
  the audit trail (never a secret).
- A limit of attempts set to 0 is refused when the server starts: it locked everybody out.

Extraction and cost:
- A PDF that only says at which page to open is read; many programs write that. A scan with the line of
  the scanning app under it is sent as a scan, not as a text of one line.
- Amounts next to each other, in the row of a pasted CSV or with thin spaces are found, so those
  invoices are no longer refused. Dates with a short month name or typographic dashes are found too,
  and a word that is also a currency code (`RON`, `CAD`) no longer flags an invoice in euros.
- Tries that timed out inside the SDK count towards the budget even if a later one answers, and the
  fallback model is set aside and charged at its own prices.

Errors that ended in a `500`:
- NUL characters in the sign-in, the search or a tag; `NaN` or a broken character in the JSON or in the
  text of a PDF; duplicates of an invoice dated in the year 1 or 9999.
- Deleting or renaming a supplier or a category while another request uses it, several extractions of
  the same new supplier at once, and deleting an account while it is being used.
- A file that is too large answers `413`, also when it is found out half way.

Webhooks:
- The address is checked with the same parser that sends the request, and names with accents work. The
  next address of a host is tried only if the connection failed, so nothing is delivered twice.

The page:
- Amounts are shown and understood as each language writes them (`1.250,40`).
- Confirming an invoice keeps what was corrected in the form. A batch leaves in the box what could not
  be stored. A change of language keeps the text of the invoice.
- An answer that arrives late no longer replaces a newer one, saving a supplier no longer clears what
  was being typed in the others, and a failed renewal of the session is tried again.
- The printed list has the invoice numbers. On a scan, the result no longer says that the total was
  found in the source.

### The issue date is looked up too (2026-12-25)
- A new review reason, `date_not_printed`: the issue date is not in the text, in figures or with the
  month in words. It finds a year read wrong, which the check of plausible dates let through.

### Invoices with several tax rates, scans in the eval (2026-12-25)
- An invoice can say how its base and its tax split by rate: `tax_lines`, a list of `rate`,
  `base_amount` and `tax_amount` (table `invoice_tax_lines`). It is optional, and when it is there it
  has to add up. An exempt part is a line with rate 0. Invoices stored before have none.
- The extractor reads it. A breakdown that does not add up is dropped and the invoice flagged for
  review, never refused for it. Two new reasons: `tax_breakdown_inconsistent` and
  `tax_breakdown_not_printed`. A base that is the sum of the printed ones is no longer flagged.
- `PATCH` replaces the breakdown (`422`, `invalid_tax_lines`, if it is not that of the amounts). If
  only the amounts change and it no longer matches, it is removed, and the history says so.
- `GET /invoices/summary` has `by_tax_rate`, the CSV a last column `tax_breakdown`, and the page shows
  it in the result, in the invoice (where it can be edited) and in the summary.
- Fixed: on a scan, the retry after figures that did not add up could make the model change a total it
  had read well, and an invoice with expenses outside the base was stored without them. The first
  total read now stands: the answer is `422`.
- Fixed: two changes of the same invoice at the same moment could end in a `500`. They now wait for
  each other.
- The eval has 10 scanned invoices (drawn from their source by `scripts/make_scans.mjs`) and three
  more invoices with several rates. The browser test uploads files.

### FastAPI up to date (2026-12-25)
- FastAPI 0.143 → 0.168.4, Starlette 1.11, Uvicorn 0.58, Pydantic 2.14.4, SQLAlchemy 2.1.10, psycopg
  3.3.10, pwdlib 0.4. The deprecation warnings of the test suite are gone.
- Every endpoint says what it returns. The type is also the documented schema, except where the
  function returns a database row: there `response_model` still chooses what goes out.
- `POST /auth/forgot-password` and `POST /auth/resend-verification` document their answer (`Message`);
  the answer itself does not change.
- The server's own requests (webhooks, breached passwords) and the tests use `httpx2` instead of
  `httpx`. It trusts the certificates of the operating system.
- Ruff also checks FastAPI and async mistakes (`FAST`, `ASYNC`) and missing return types in `src`.

### The look of the page (2026-12-25)
- The sign-in screen shows what the service does: the text of a synthetic invoice and the slip that
  comes out of it, drawn by the same module as a real result (`slip.js`). A test puts the example
  through the rules of the extractor.
- One scale for the whole page: spacing in steps of 4 px, five text sizes and weights up to 600, kept
  by a test. The accent marks the action or the section in use; the double rule goes under totals.
- A status is a dot and a word; only *Overdue* and *Check* are filled. The account page no
  longer has five filled buttons, and the tools of the invoices list are small ones.
- Fixed: rows of the lists with broken lines and numbers cut at the hyphen, bars by category that did
  not share a scale, cards that touched each other, the stretched *Add* button of the suppliers, the
  privacy note in the accent colour, and on a phone the filters and the names of the suppliers.
- Labels, hints and empty lists end without a period, in the four languages; the account page calls
  *Email status* what was a second *Email address*.

### Security, second part (2026-12-25)
- **API change**: `POST /api-keys` and `POST /webhooks` need the `password`. New keys expire in 90 days
  unless `expires_in_days` says otherwise (`null`: never). Existing keys and webhooks do not change.
- **API change**: `POST /auth/2fa/enable` ends the other sessions and returns a new token for this
  one. Tokens issued before this version stop working: everybody signs in once more.
- `POST /auth/sign-out` ends one session on the server; the page's *Sign out* uses it. A session
  ends 12 hours after the sign-in. `/auth/logout` also switches the webhooks off.
- The cost of an extraction is set aside before the model is called, timeouts count, and one user
  has at most three calls in flight (`429`).
- Limits of invoices, suppliers and categories per user (`409`, `storage_limit`); the history of an
  invoice, and the keys that no longer work, are pruned.
- Emails limited per mailbox, all sign-ins per IP, new-sign-in notices per day; after a password reset
  every place is new. A review reason for a supplier that takes its tax id from an invoice
  (`tax_id_learned`). Security-policy reports limited per client, and the dropped ones counted.
- New settings: `SESSION_MAX_AGE_HOURS`, `LLM_MAX_CONCURRENT_CALLS_PER_USER`,
  `MAX_INVOICES_PER_USER`, `MAX_SUPPLIERS_PER_USER`, `MAX_CATEGORIES_PER_USER`, `LOGIN_MAX_PER_IP`,
  `EMAIL_MAX_PER_ADDRESS`. New table: `ended_sessions`.
- Tests that shared a database session no longer rely on pauses for their order.

### Security (2026-12-25)
- **API change**: `POST /auth/2fa/enable` needs the `password`, and `POST /auth/2fa/recovery-codes`
  a two-factor `code`. Wrong codes count towards the same limit as wrong passwords.
- **Accounts**: a password reset or change switches the webhooks off and cancels pending reset
  links; neither can be undone by a request that was already running. The email is refused as a
  password there too, and invalid reset links are limited per IP.
- **Shared resources**: no slow step holds a database connection; bounded shares per user for
  PDFs, webhook deliveries, downloads and repeated extractions; deadlines for uploads (`408`,
  `upload_timeout`) and for each webhook attempt; an IPv6 client is its /64.
- **PDFs** are read in a separate process with a memory ceiling, a deadline and no secrets.
- Prompt-tag, code-fence, summary and duplicate searches take time in proportion to the input.
- Formula protection in the CSV also after a `;`; database errors, webhook addresses and invoice
  figures stay out of the logs; rate-limit keys and recovery codes are stored as keyed hashes.
- New settings: `UPLOAD_TIMEOUT_SECONDS`, `PDF_PARSE_MEMORY_MB`, `PDF_MAX_CONCURRENT_PARSES`,
  `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`.
- The page drops the answers of a session that has ended.

### Added
- **PDF upload** (`POST /api/invoices/extract-file`): text PDFs are read as text and checked as
  usual; scans go to the model as a document (up to 3 pages). Hostile PDFs are refused.
- **Accounts**: sessions with revocable tokens (`/auth/refresh`, `/auth/logout`), password change
  and reset by email, email verification (optional), account export and deletion.
- **Idempotent extraction**: the same text or file returns the stored invoice
  (`Idempotent-Replay: true`) without spending anything.
- **Review flow**: extractions with weak evidence are flagged (`needs_review`) with reasons; a
  person confirms or corrects them; corrections are recorded by field; `GET /api/usage/quality`.
- **Tool-call output mode** (`LLM_OUTPUT_MODE=tool`) and an optional fallback model for the
  retry attempt. Nine more eval cases (injection variants, other languages, page noise).
- **Invoice views**: search, sorting, total count, summary by currency/month/category, CSV export
  with spreadsheet-formula protection.
- **Web page v2**: Spanish and English, PDF drop zone, review, detail/edit/delete dialog, summary,
  suppliers, account page, session renewal, links from emails.
- Request ids (`X-Request-ID`), `/api/health/live` and `/api/health/ready`, `invoices.updated_at`.
- Security hardening: body size limits, security headers, pinned CI actions and base images,
  pip-audit, Trivy, gitleaks, CodeQL, Dependabot, a coverage floor in CI.

- Best practices: unexpected errors answer a JSON 500 with the request id and no details; richer
  OpenAPI metadata; `tests/test_api_contract.py` (every non-public route needs a token, unique
  operation ids, bounded page sizes); database CHECK constraints for totals and currency;
  `scripts/e2e_smoke.mjs` browser smoke test run in CI; `uv lock --check` and JS syntax checks in
  CI; `.editorconfig`, pre-commit config, CONTRIBUTING, PR and issue templates, CODEOWNERS.

- **Remaining roadmap**: `/api/v1` (old `/api` kept as a hidden alias), opt-in RFC 9457 errors,
  invoice status state machine, keyset pagination (`after` / `X-Next-Cursor`), type checking with
  `ty` in CI, prompt-caching flag, "amount not printed in the source" review flags, Prometheus
  metrics, `security.txt`, and a DML-only database role with `MIGRATION_DATABASE_URL`.

- **Invoice features**: due date and `paid_at` (set when the status becomes `paid`), `overdue`
  filter, amount range and repeatable `status` filters, tags (`tag` filter, `GET /invoices/tags`),
  change history (`GET /invoices/{id}/history`), possible-duplicate detection
  (`GET /invoices/duplicates` and a `possible_duplicate` review reason), trash with restore
  (`/invoices/trash`, 30 days), JSON export, batch extraction (`POST /invoices/extract-batch`).
  A single flight per user and input: the same text sent twice at once calls the model once.
- **Account security**: personal API keys (`/api-keys`, read-only or full, hashed, revocable; never
  reach the account), two-factor sign-in (TOTP + recovery codes, no new dependency), email on a
  sign-in from a new network, audit trail (`/users/me/audit`), JWT signing-key rotation
  (`JWT_SECRET_KEY` / `JWT_PREVIOUS_SECRET_KEY`, `kid` header), a local list of common passwords.
- **Webhooks** (`/webhooks`): signed (HMAC-SHA256), public hosts only (checked at registration and
  again at delivery, the checked address is the one connected to, no redirects), three attempts, switched
  off after repeated failures.
- **Page**: two-factor on the sign-in form, security section (two-factor, API keys, activity),
  due date, overdue filter and badge, tags, trash.
- **Quality**: property tests (Hypothesis), migration tests (up/down/up, models match migrations),
  OpenAPI snapshot, fuzzing of the PDF reader, real coverage 98% (floor 95%), 13 more eval cases
  (57 in total), `currency_mismatch` review reason, cost per invoice and a run history in the
  eval report (`python -m evals.history`), `scripts/backup_db.py` (dump + verified restore),
  CycloneDX SBOM in CI.

- **Stable error codes**: every error body has a `code` next to `detail` (`errors.py`), documented in
  OpenAPI and translated by the page.
- **Page**: Portuguese and French; light, dark or system theme; monthly chart in SVG with a table
  view; batch extraction and several PDFs at once; webhooks, possible duplicates, change history,
  JSON export, amount range, columns and page size to choose; keyboard shortcuts; loading, error and
  offline states. Only the language in use is downloaded.
- **Operations**: CSP violation reports, an email to the owner when failed sign-ins lock an account
  out, a log line that says why extraction answered 503, `docs/OPERATIONS.md`, `docs/PERFORMANCE.md`.
- **Pagination**: suppliers and categories have the same cursor as invoices; an index serves the
  default invoice list (2006 pages read → 23, for a user with 20 000 invoices).
- **Model**: `LLM_EFFORT`, and eval options to compare models and efforts (`--model`, `--prices`,
  `--effort`); Claude Haiku 5.5 at its default effort stays the choice (98.6% of 48 invoices).
- **Tests**: parallel runs with a database per worker (132 s → 24 s), a mutation checker for the amount
  rules, odd PDFs, a browser test with 40 checks, type checking of the tests, a size limit for the page.
- Scripts: `load_api.py`, `explain_queries.py`, `mutation_check.py`.

### Fixed
- An ascending export ordered invoices of the same date differently from the list on screen.
- The page's `/` shortcut did not reach the search box from another section.
- The change history stored tags as a Python list (`['a', 'b']`) instead of `a, b`.
- The "skip to content" link of the page jumped to another section.
- Running a migration in the same process silenced the application's loggers.
- `printed_amounts` crashed on numbers of 27+ digits; supplier keys now fold dotless i and
  compatibility letters (found by the property tests).
- A quote, proforma or delivery note was stored as an invoice; the prompt now refuses them.

### Changed
- The invoices router is split by concern (list and edit, reports, trash) with its queries and rules in
  services; the duplicated ownership lookups are one function (`ownership.py`).
- Dependabot opens one grouped pull request a month instead of one per package every week.
- Extraction rejects a recomputed total that is not printed in the source; the prompt strips
  its own delimiter tags from the invoice text.
- `llm_calls.user_id` is nullable and set to NULL when the user is deleted (spend history is kept).

## First release
CRUD and authentication, async extraction with usage and cost recording, daily budgets and rate
limits, a 35-case synthetic eval, Docker, CI, and a public demo on Render.
