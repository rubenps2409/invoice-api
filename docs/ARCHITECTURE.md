# Architecture

```mermaid
flowchart LR
    Browser["Browser<br/>static page (ES modules)"] -->|HTTPS, JWT| Edge
    Client["API client"] -->|HTTPS, JWT| Edge

    subgraph App["FastAPI process (async)"]
        Edge["Middleware<br/>security headers → request log + id → body size limit"]
        Routers["Routers<br/>auth, two-factor, users, API keys, extraction,<br/>invoices (+ reports, trash), suppliers,<br/>categories, webhooks, usage, health, CSP reports"]
        Deps["Dependencies<br/>token or API key, flood limit,<br/>verified user, extraction rate"]
        Services["Services<br/>extraction, pdf_text, review, idempotency,<br/>invoice_creation, invoice_queries,<br/>invoice_changes, duplicates, trash, llm_usage,<br/>rate_limit, webhooks, two_factor, audit, email"]
        Edge --> Deps --> Routers --> Services
    end

    Services -->|AsyncSession, psycopg| PG[("PostgreSQL<br/>users, invoices, invoice_tax_lines,<br/>suppliers, categories,<br/>llm_calls, rate_limit_events, webhooks,<br/>api_keys, ended_sessions, invoice_changes,<br/>invoice_trash, audit_events and others")]
    Services -->|"AsyncAnthropic<br/>(slot-limited, no DB connection held)"| LLM["Anthropic API"]
    Services -->|SMTP, optional| Mail["Mail server"]
    Services -->|"signed POST, public addresses only"| Hooks["User webhooks"]
    Services -->|"k-anonymity range query"| HIBP["Pwned Passwords"]
```

## One extraction request

```mermaid
sequenceDiagram
    participant C as Client
    participant R as Router
    participant DB as PostgreSQL
    participant X as Extraction service
    participant M as Model

    C->>R: POST /api/invoices/extract (text or PDF)
    R->>R: authenticate, rate limit, size checks
    R->>DB: same input already stored for this user?
    alt replay
        R-->>C: 200 stored invoice (Idempotent-Replay: true)
    else new input
        R->>DB: spent today (user, service) under the caps?
        R->>DB: set aside the most it can cost, commit: release the connection
        R->>X: extract(text | pdf, user's categories)
        X->>M: prompt + delimited, sanitised invoice
        M-->>X: JSON (or tool call)
        X->>X: schema, arithmetic, total printed? (one repair retry)
        X-->>R: invoice + attempts + review reasons
        R->>DB: record every attempt in llm_calls, in place of what was set aside
        R->>DB: create supplier/category/invoice (unique constraint → 409)
        R-->>C: 201 invoice (needs_review when evidence is weak)
    end
```

## Layers

| Layer | Holds | Does not hold |
|---|---|---|
| `routers/` | paths, status codes, dependencies | business rules |
| `schemas/` | request/response contracts, amount checks | database access |
| `models/` | tables, constraints, column sizes (named constants) | HTTP |
| `services/` | extraction, queries, PDF parsing, limits, email | request/response objects |
| `errors.py`, `ownership.py` | the error body and its codes; "find it only if it is mine" | rules of one resource |
| `static/` | the page: plain ES modules, no build | any secret |

Every error leaves as `{"detail", "code"}` from one place (`errors.py`), whatever raised it.

## Data ownership

Every row of `suppliers`, `categories` and `invoices` has a `user_id`, and every query filters on
it. `llm_calls` keeps its rows when a user is deleted (`user_id` becomes NULL) so spending
history stays correct.

## Where state lives

PostgreSQL: everything durable, including the rate-limit counters and daily budgets. Process
memory: the per-user flood limiter and the caps on model calls in flight. The JWT is stateless
except for its `ver` claim, compared with `users.token_version`, and its session id, looked up in
`ended_sessions`.
