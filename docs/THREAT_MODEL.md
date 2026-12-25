# Threat model

Method: STRIDE over the trust boundaries below. "Control" points at where the code does it.

## Assets

1. Users' invoices and the personal data in them. 2. Account credentials and tokens. 3. The
Anthropic budget (money). 4. Availability of the service for everyone.

## Trust boundaries

Internet ↔ app (every request is hostile) · app ↔ model (the invoice text is hostile, the model
output is untrusted) · app ↔ database (trusted, one role) · browser page ↔ API (the page is
served by the API itself, same origin).

## STRIDE

| | Threat | Control |
|---|---|---|
| **S**poofing | Credential stuffing, guessing | Argon2id; limits per IP and per IP+email checked before hashing; breached-password check; generic login error; optional second factor; the owner is told by email of a lockout or a sign-in from a new place |
| | Stolen or stale token | short expiry; signing out ends that session on the server; `ver` claim revoked by logout everywhere, password change and two-factor being turned on; a session cannot be renewed past 12 hours; `iss`/`aud` checked |
| | A stolen session turned into lasting access | API keys and webhooks need the password; keys expire in 90 days by default; signing out everywhere switches the webhooks off |
| | Whoever got in stays in after the owner resets the password | a reset closes sessions, keys, webhooks and other reset links; what changes the access to an account locks its row and checks the session again; two-factor changes need the password and a code |
| | Forged `X-Forwarded-For` to dodge limits | the header is never read in code; only uvicorn's trusted-proxy setting |
| **T**ampering | Prompt injection in an invoice | delimiters + "data, not instructions", delimiter tags stripped, schema + arithmetic + printed-total validation, review flag (also when an invoice gives a known supplier its tax id) |
| | Malicious PDF | magic bytes, size and page caps; parsed in a separate process with a memory ceiling, a deadline and no secrets in its environment; active content refused; text extraction only |
| | CSV formula injection in the export | text starting with `=+-@` is prefixed with `'`, also after a `;`, a tab or a line break inside the cell |
| | Editing another user's record by changing an id | owner filter on every query; cross-user tests |
| **R**epudiation | "I never did that" | request log with id, status and duration; `llm_calls` ledger of every model call; corrections recorded by field |
| **I**nformation disclosure | Logs leaking invoice data | log lines carry method, path (control chars escaped), status, duration, request id only; database errors hide their values; webhook addresses and invoice figures are not logged |
| | User enumeration | login, forgot-password and resend answer identically. **Accepted**: registration answers 409 for a taken email |
| | Sensitive data in caches | `Cache-Control: no-store` on `/api`; page revalidates |
| | XSS | page builds text nodes only; CSP `default-src 'none'` whose violations are reported (`/api/v1/csp-report`: directive and host only, bounded in size and rate); no inline code; tests keep the rules |
| **D**enial of service | Giant bodies, decompression bombs | per-route body limits (8 KB for the forms without an account), page/size/time/memory caps on PDFs, a deadline for uploads |
| | Holding the shared connections, threads or slots | the session closes before the answer is sent and before any slow step; bounded shares per user for PDFs, webhooks, downloads and repeated extractions; own thread pools for DNS and PDFs; `idle_in_transaction_session_timeout` as a net |
| | Text built to be slow to process | patterns that take time in proportion to the text, tested with hostile input |
| | Model-cost exhaustion | per-user and global daily USD budgets with the cost set aside before each call, timeouts counted at their highest cost, per-user extraction rate, caps on calls in flight per user (429) and in all (503), idempotent replay costs nothing |
| | Filling the database | limits of invoices (trash included), suppliers and categories per user; the history of an invoice and the keys that no longer work are pruned |
| | Flooding a mailbox, or burying the notice that matters | emails limited per address, whoever asks; new-sign-in notices limited per day, all of them in the audit trail |
| | Slow database queries | `statement_timeout`, bounded pool, bounded list sizes and export rows |
| | One user locking another out | failed logins are never counted per email alone |
| **E**levation of privilege | Using an unverified account | optional `REQUIRE_EMAIL_VERIFICATION` gates extraction |
| | Supply-chain compromise | locked dependencies, pip-audit, Trivy, gitleaks, CodeQL, Dependabot, pinned actions and images, SRI for Swagger UI |
| | Container breakout | non-root, read-only root filesystem, dropped capabilities, no-new-privileges |

## Residual risk

Registration enumeration (accepted), process-local flood limiter, single database role by default (see `docker/db-roles.sql`), the
model being wrong with valid arithmetic (flagged, not eliminated), and the shared-IP effect
behind the demo's proxy. Each is also listed in `SECURITY.md` or the README.
