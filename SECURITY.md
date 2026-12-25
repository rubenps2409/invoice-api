# Security policy

This is a demonstration project, but it is built as if it handled real invoices.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting on the
repository (Security tab → "Report a vulnerability"). Include what you found, how to
reproduce it and the impact. Do not include real invoices or personal data: use synthetic ones.

## What is in scope

The API, the web page served at `/`, the Docker image and the CI workflows in this repository.
The public demo runs on free tiers; do not load-test it or try to exhaust its daily budget.

## What the code already does

See `docs/THREAT_MODEL.md` for the reasoning. In short:

- **Authentication**: Argon2id passwords (hashed off the event loop), checked against the
  Have I Been Pwned range API with k-anonymity (only a 5-character hash prefix leaves the
  server; fails open). JWTs carry `iss`, `aud`, `iat`, `exp`, a per-user `ver` and the session they
  belong to (`sid`, `auth_time`). Signing out ends that session on the server; signing out
  everywhere, a password change or reset, and turning two-factor on bump `ver`, so every older
  token stops working at once. A session ends 12 hours after the sign-in, however often it is
  renewed (`SESSION_MAX_AGE_HOURS`).
- **Lasting access asks for the password**: creating an API key or a webhook needs it, with the same
  limit of wrong tries as the rest, so a session left open cannot be turned into a permanent way
  in. Keys work for 90 days unless told otherwise.
- **Getting an account back**: a password reset ends the sessions, revokes the API keys, cancels
  the other reset links and switches the webhooks off (the owner enables again the ones they
  recognise); it also turns two-factor off if the address had never been verified. A password
  change, and signing out everywhere, switch the webhooks off too. After a reset every place is
  new, so the next sign-in is told by email. Changes to how an account is reached lock its row
  and check the session again, so a request already running cannot undo a reset. Turning
  two-factor on, off or renewing its recovery codes asks for the password and a code.
- **Abuse limits**: login, registration and invalid reset links per client IP (keyed hashes in
  PostgreSQL; an IPv6 client is its /64), failed logins per IP+email and per IP (never per email
  alone), all sign-ins per IP (each costs a password hash), a per-user request flood limit (API
  keys counted apart from sessions), a per-user extraction rate, and daily USD budgets per user and
  for the whole service. The cost of a call is set aside before it is made, so extractions at the
  same time see each other, and one whose result is lost or that times out still counts.
- **Mailboxes**: each address gets a few emails of each kind per hour whoever asks, and an account at
  most three new-sign-in notices a day; the audit trail keeps them all.
- **Storage**: invoices (the trash included), suppliers and categories per user are limited, and the
  history of an invoice keeps its latest changes (`409`, `storage_limit`).
- **Fair shares**: no slow step (the model, a PDF, an upload, a webhook, a password hash) holds a
  database connection, and each user has a bounded share of the model calls, the PDF readers, the
  webhook deliveries and the downloads, with a deadline for each.
- **Authorization**: every query filters by the owner; there is a cross-user test per resource.
- **Untrusted input**: invoice text is delimited and treated as data (and the delimiter tags are
  stripped from it); the model's answer must pass schema and arithmetic checks and the total
  must be printed in the source. PDFs are parsed with pypdf in a process of their own, with a
  memory ceiling, a deadline and an empty environment, and are refused when encrypted, too long,
  or carrying `/AA`, `/JavaScript`, embedded files or an `/OpenAction` that does more than say
  where to open the file.
- **Errors**: a `422` says which field is wrong and why, never what was sent.
- **HTTP edge**: request body size limits (a bigger one only for the upload route), security
  headers on every API response, a strict Content-Security-Policy on the page (`default-src
  'none'`, no inline code), HSTS in production, log lines that never carry query strings,
  headers, bodies or IPs, and a request id on every response.
- **Violation reports**: the page's policy reports what it blocks to `/api/v1/csp-report`, an
  unauthenticated route that accepts 16 KB, 10 reports a minute per client and 60 per process, counts
  the ones it drops, and logs only the directive and the host.
- **Privacy**: account export (`GET /api/users/me/export`), account deletion
  (`DELETE /api/users/me`), optional retention for the LLM call log. Invoice text is never
  stored; only extracted fields are.
- **Supply chain**: dependencies locked and audited in CI (`pip-audit`), container scanned
  (Trivy), secrets scanned (gitleaks), CodeQL, Dependabot, and GitHub Actions and base images
  pinned by digest. Swagger UI is loaded from a pinned version with Subresource Integrity.

- **Observability**: `GET /api/v1/metrics` (Prometheus text) exists only when `METRICS_TOKEN` is
  set and compares the bearer token in constant time; labels are route templates, never ids.
  `/.well-known/security.txt` is published when `SECURITY_CONTACT` is set.

## Known and accepted risks

- Registration reveals whether an email is already registered (a `409`). Hiding it would need
  email confirmation before account creation; for a demo the usability trade-off was accepted.
- The per-user flood limiter keeps its counters in process memory: with several workers each
  has its own count. The login, registration and budget limits live in PostgreSQL and are exact.
- Behind a proxy the client IP is the proxy's unless `FORWARDED_ALLOW_IPS` is set correctly
  (see the README). It is never read from `X-Forwarded-For` in code.
- The default setup uses one database role. For production use `docker/db-roles.sql` and
  `MIGRATION_DATABASE_URL` so the running app cannot change the schema.
- Personal API keys and sessions are independent: logging out or changing the password ends
  sessions but not keys (a password *reset* revokes them), because scripts depend on them. The page
  says so next to the button. Revoke a key from the account page.
- A supplier known only by its name takes the tax id of the first extracted invoice that has one.
  That invoice is flagged for review, so a person sees it, but the tax id is stored at once.
- The storage limits are counted without a lock: requests at the same time can pass them by a few
  rows.
- The memory ceiling of the PDF reader exists on Linux only (the image, the CI). On Windows, a
  development machine, only the deadline applies.
- Two-factor guesses are limited per IP and per IP+email like passwords, not per account: an
  attacker who knows the password and rotates IPs gets about 3 chances in a million per guess.
  The two-factor secret is derived from `SECRET_KEY`: changing it resets two-factor enrolments,
  recovery codes, webhook secrets and the new-sign-in memory (rotate `JWT_SECRET_KEY` instead).
- Restoring an invoice from the trash brings back the invoice itself, not its change history nor the
  record of which fields the owner corrected: those rows are deleted with it.
- Webhook deliveries run in the API process after the response, bounded (20 in flight, 3 attempts,
  5 s each, 4 at once per user) but not durable: a restart can drop a delivery, and so can a line
  of more than 100 waiting for the same user. A durable queue would fix it.
- The JWT `kid` header is the first 8 hex digits of the SHA-256 of the signing key.
- Prompt-injection defense is layered (delimiters, validation, arithmetic) but a model can
  still be wrong with a passing schema. Uncertain extractions are flagged for review rather
  than trusted.
