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

**And why a session id too?**
The version ends every session or none. Signing out of one device must end that one, also for
whoever copied its token, without closing the others. The token carries a session id and the time
of the sign-in; renewing it keeps both. Signing out writes the id in `ended_sessions` until its
tokens have expired, so the table stays small: it holds the sessions that were ended by hand in the
last hour, not every open one. The check is part of the query that already reads the user. The time
of the sign-in puts an end to the renewals: 12 hours, or a stolen token could live for ever.

**Why is the cost of an extraction written before calling the model?**
Counting it afterwards leaves three holes: extractions that start together all see the budget as it
was, a process that dies (or a database that does not answer) loses the record of money already
spent, and a call that times out may be charged without saying how much. So the most it can cost is
set aside first, in a transaction that lets one through at a time, and the real figures replace it.
What stays without an answer (`unfinished`) counts at that highest cost: a wrong guess stops
extractions a little early, never late.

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

**How do you evolve an API without breaking clients?**
Routes live under `/api/v1` (the documented ones). The old `/api/...` paths answer the same, hidden
from the schema, so nothing built earlier breaks. Errors keep `{"detail": ...}` unless the client
sends `Accept: application/problem+json`, then they are RFC 9457 documents: content negotiation
instead of a breaking change.

**Why a status state machine, and why is "cancelled" final?**
`paid → pending` is almost always a mistake and loses information. The allowed moves are one
dict (`STATUS_TRANSITIONS`), the API answers 409 for the others, and the page offers only the
valid ones (a test keeps both lists equal). A wrong cancellation is fixed with a new invoice.

**Why keyset pagination next to `skip`?**
`skip` allows jumping to any page but shifts when rows are inserted. The `after` cursor (opaque,
tied to the sort and order it was made for) continues exactly where the previous page ended.

**Does prompt caching save money here?**
Yes, measured with the real model (3 invoices in a row): about 1,950 input tokens per call
without caching, about 350 billed-equivalent with it (the instructions and few-shot examples are
read from the cache at 0.1x; only the invoice is new). A call that finds the cache cold pays
1.25x on the cached part, so with sparse traffic it costs a little more. It is on by default
(`LLM_PROMPT_CACHING`); cached tokens are counted at their price so the budgets stay honest.

**JSON mode or forced tool call?**
Measured on 44 synthetic cases, 3 runs each: JSON mode 98.2% of invoices fully correct, tool
mode 84.2% (and 66% more input tokens). Both refuse every bad input. JSON mode stays the default.

**Why the smallest model, and why not a stronger one for the retry?**
Measured on the 57 cases there were then (2026-12-25): Claude Haiku 5.5 gets 98.6% of invoices fully right and only
ever misses the optional category; Claude Sonnet 5.6 gets 100% at about 14 times the cost per invoice.
Haiku needed no retry in any extraction case, so a stronger model for the retry
(`LLM_FALLBACK_MODEL`) would almost never run: the option exists, is off, and Sonnet is the one to
put there if real invoices turn out harder than the synthetic ones. Asking Haiku to think less
(`LLM_EFFORT=low`) saves a quarter of the cost and drops to 91.7%, so the default effort stays.

**Can the cached prefix be tuned further?**
No. The instructions and the examples come first and never change; the user's categories and the
invoice come after the last cache mark. The fixed part (about 1,700 tokens) is well above the 512
tokens the model needs to cache. The one-hour cache would cost 2x per write instead of 1.25x to help
only when calls are 5 to 60 minutes apart, for a prompt that costs 0.02 cents uncached.

**Why "evidence" flags instead of model confidence scores?**
Models are poorly calibrated about their own certainty; a check against the source text is
not. Each amount and identifier is compared with the figures printed in the text, and anything
not found is flagged. So is the issue date, whose parts have to be together: the year alone is often
in the invoice number too. The only two mistakes of the last eval were a year read wrong, and this
finds both. Run offline over the 51 text invoices of the eval, it flags two: one whose
items share a rate, so its figures by rate are sums, and one whose text also names another currency.

**How would you stop a compromised app from wrecking the database?**
`docker/db-roles.sql` creates a role with row rights only; migrations connect as the owner
through `MIGRATION_DATABASE_URL`. Verified on a scratch database: INSERT/UPDATE work, DROP,
ALTER and CREATE are refused.

**Why derive secrets (two-factor, webhooks) instead of storing them?**
The app must be able to recompute them, but a copy of the database should not be enough to forge
a code or a signature. HMAC(SECRET_KEY, id + random salt) gives that without a cipher of our own
or a new dependency. The cost is that changing SECRET_KEY resets them, which is why the token
signing key can be rotated separately.

**How can a webhook be a safe thing to offer?**
A user-supplied URL is an invitation to reach the server's own network. Only https; every address
the name resolves to must be public (including IPv4 hidden in IPv6 forms); the check is repeated at
delivery; the connection goes to the address that was checked (certificate and Host still use the
name), so DNS rebinding finds nothing to change; redirects are not followed and the answer's body
is never read.

**Why not a queue for the webhooks?**
Three bounded attempts after the response are enough for a demo and add no infrastructure. The
price (a restart can lose a delivery) is written in SECURITY.md next to the fix.

**Why is deleting an invoice a move to a trash table?**
Rows with the same unique keys cannot coexist, so a `deleted_at` flag on `invoices` would block
re-entering the number. Moving the row (as JSON) keeps the unique constraint and the queries
untouched, and restoring re-checks supplier, category and number.

**Why no repository classes, and no hierarchy of domain errors?**
The queries live in one module per concern (`services/invoice_queries.py`), and `ownership.py` has the
one lookup that every route needs: find it, but only if it is mine. A class per table would add a
layer whose methods are called once. Services raise their own small exceptions, routers turn them into
an `ApiError` with a stable `code`; a shared base class would only be caught where it is raised.

**Why are the settings a flat list?**
Grouping them into nested models would rename the environment variables of every deployment
(`LLM__MODEL`) to make one file prettier. The related ones sit together with their reason next to them,
and the combinations that make no sense are refused at start.

**Why does every error carry a code?**
The page is translated, and matching English sentences to translate them breaks when somebody improves
the wording. `code` is the contract; `detail` can change. A test checks that every code has a
translation or a reason not to.

**Why no charting library for one chart?**
The policy of the page allows only its own files, and a library is hundreds of kilobytes for one series
of columns. It is about 150 lines of SVG, reads with the arrow keys, and has the same figures in a
table below for whoever cannot see it.

**Why is every PDF read in a process of its own?**
A page of a few hundred bytes can describe gigabytes of text, inside one call of the parser that
nothing in the same process can interrupt: a deadline checked between pages never gets its turn. The
operating system can stop a process, so the parser gets one with a memory ceiling, a deadline and an
empty environment. The price is starting Python each time: about 0.15 s, or 2 to 3 s on the tenth
of a CPU of the demo. A pool of warm processes would save that and keep the state of one file for
the next; it is not worth it at this size.

**Why does a session close before the answer is sent?**
There are 15 database connections for everybody. By default the framework keeps the session of a
request until its background tasks end, so one user with a few slow webhooks could hold them all.
The rule is simpler to keep than to remember: no slow step holds a connection, and
`tests/test_connections.py` checks each one.

**Why does changing the password switch the webhooks off?**
Whoever changes it may be putting somebody else out, and a webhook is a copy of every invoice sent to
an address. Switching it on again takes the owner one click; finding out that it was never theirs
could take months.

**Why ask for the password to create an API key or a webhook?**
Both outlive the session. Without it, a few minutes with somebody's open browser were enough to keep
a copy of every invoice from then on. It is a breaking change of the API, accepted because creating
one is rare and done by a person. Keys also expire in 90 days unless asked otherwise: a forgotten key
should stop by itself.

**How is an invoice with several tax rates stored?**
As rows of its own table, one per invoice and rate, not as JSON: the summary adds them up by rate, and
the database checks each one. The invoice keeps its total base and tax, so nothing that read them
changed. The rows are always loaded with the invoice (the one relationship that is not `lazy="raise"`),
in one extra statement per list. Old invoices have no breakdown and none was made up for them.

**What if the breakdown the model gives is wrong?**
The invoice is stored without it and flagged. Refusing it would lose an invoice whose main figures are
right for the sake of an optional detail. The same idea applies to `PATCH`: a client that does not
know the field can still change the amounts, and a breakdown that no longer matches is removed.

**What did the scans in the eval find?**
That our own retry was the problem. On an invoice with expenses outside the base, the model read the
printed total 12 times out of 12; told that the figures did not add up, it changed the total in 8. With
text, the total is looked up in the source; a scan has no text, so the first total read now stands for
the printed one. That case went from 4 refusals in 12 to 8 in 8. The price: a total misread at first
cannot be corrected by the retry, and the invoice is refused.

**What was deliberately not done?**
Taxes that share a base (the equivalence surcharge) in the breakdown, a released and signed image
(needs a registry decision), and tests in browsers other than Chrome.

**What would change at 100× the load?**
A worker queue for extraction (the endpoint would return 202), Redis or a shared store for the
flood limiter, a read replica for summaries, and a separate runtime database role.
