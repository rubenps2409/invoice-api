# Changelog

Dates are when the work landed on its branch. Nothing below is released under a version number.

## Unreleased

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

### Fixed
- `printed_amounts` crashed on numbers of 27+ digits; supplier keys now fold dotless i and
  compatibility letters (found by the property tests).
- A quote, proforma or delivery note was stored as an invoice; the prompt now refuses them.

### Changed
- Extraction rejects a recomputed total that is not printed in the source; the prompt strips
  its own delimiter tags from the invoice text.
- `llm_calls.user_id` is nullable and set to NULL when the user is deleted (spend history is kept).

## First release
CRUD and authentication, async extraction with usage and cost recording, daily budgets and rate
limits, a 35-case synthetic eval, Docker, CI, and a public demo on Render.
