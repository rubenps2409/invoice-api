# Decisions, as questions an interviewer might ask

**Why not trust the model's JSON once it validates?**
A schema checks shape, not truth. The real failure here is a model that cannot make printed
figures add up and quietly recomputes the total. So the service also checks
`base + tax − withholding = total` (within one cent), that all three share a sign, and that the
total is *printed in the source text*. Anything weaker (retried, scanned, number or tax id not
found in the text, odd date) is stored but flagged `needs_review` with the reasons.

**Why is the invoice text inside delimiters, and why strip the delimiter tags?**
Invoice text is attacker-controlled. Delimiters plus "this is data" is only a convention; a text
containing `</invoice>` could close the block. The tags are removed (in a loop, until stable)
before wrapping. The eval set has injection variants to measure it, not to prove it.

**Why PostgreSQL for rate limits and budgets instead of Redis?**
One less service, state survives restarts, and counts are exact across processes. The cost is a
write per limited request, acceptable here. Advisory locks make "check then record" atomic so
parallel requests cannot all slip under a limit. The cheap per-user flood limiter is in memory
on purpose: it only has to stop floods, and a miss is harmless.

**Why count failed logins per IP+email and per IP, never per email?**
Per email alone lets anyone lock a victim out. The limit is checked before the password is
hashed, so a blocked attacker also cannot burn CPU on Argon2.

**Why do JWTs carry a version?**
Stateless tokens cannot be revoked. A `ver` claim compared with `users.token_version` gives
logout-everywhere and password-change revocation for one integer column and one comparison.

**Why is the database connection released during the model call?**
A model call takes seconds. Holding a pooled connection that long caps concurrency at the pool
size. The endpoint rolls back before the call and takes a connection again to save. A semaphore
caps calls in flight and answers 503 immediately instead of queueing.

**Why idempotent extraction by hash?**
Retries and double-clicks should not cost twice or create duplicates. The hash of the text (or
file) identifies the previous result, returned before the budget check. Only the hash is kept,
never the text.

**Why is PDF text extraction done locally when the model reads PDFs?**
Text we extract ourselves can be checked ("is the total printed?"). A scan has no text, so it is
sent to the model as a document and flagged for review since nothing can be compared.

**Why `Decimal` and a one-cent tolerance?**
Floats cannot hold money. The tolerance exists because invoices round per line.

**Why a plain-JavaScript page served by the API?**
No build, no dependencies, no CORS, one deploy, and a CSP that can be `default-src 'none'`. The
trade-off is more manual code; the rules that keep it safe are enforced by tests.

**What was deliberately not done?**
Prompt caching (cannot be measured without paid calls), per-field confidence (models are
poorly calibrated), per-line tax rates (a modelling decision for the product owner), RFC 9457
error bodies and `/api/v1` (breaking changes for existing clients), a type checker in CI
(the current checkers report many false positives on the SDK types), a state machine for invoice
status (it would be a behaviour change), cursor pagination (offset is enough at this size).

**What would change at 100× the load?**
A worker queue for extraction (the endpoint would return 202), Redis or a shared store for the
flood limiter, a read replica for summaries, and a separate runtime database role.
