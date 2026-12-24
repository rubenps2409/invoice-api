# Architecture

```mermaid
flowchart LR
    Browser["Browser<br/>static page (ES modules)"] -->|HTTPS, JWT| Edge
    Client["API client"] -->|HTTPS, JWT| Edge

    subgraph App["FastAPI process (async)"]
        Edge["Middleware<br/>security headers → request log + id → body size limit"]
        Routers["Routers<br/>auth, users, invoices, suppliers,<br/>categories, extraction, usage, health"]
        Deps["Dependencies<br/>token + version check, flood limit,<br/>verified user, extraction rate"]
        Services["Services<br/>extraction, pdf_text, review, idempotency,<br/>invoice_creation, llm_usage, rate_limit,<br/>concurrency, email, passwords"]
        Edge --> Deps --> Routers --> Services
    end

    Services -->|AsyncSession, psycopg| PG[("PostgreSQL<br/>users, invoices, suppliers, categories,<br/>llm_calls, rate_limit_events,<br/>one_time_tokens, invoice_corrections")]
    Services -->|"AsyncAnthropic<br/>(slot-limited, no DB connection held)"| LLM["Anthropic API"]
    Services -->|SMTP, optional| Mail["Mail server"]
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
        R->>DB: roll back: release the connection
        R->>X: extract(text | pdf, user's categories)
        X->>M: prompt + delimited, sanitised invoice
        M-->>X: JSON (or tool call)
        X->>X: schema, arithmetic, total printed? (one repair retry)
        X-->>R: invoice + attempts + review reasons
        R->>DB: record every attempt in llm_calls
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
| `services/` | extraction, PDF parsing, limits, email | request/response objects |
| `static/` | the page: plain ES modules, no build | any secret |

## Data ownership

Every row of `suppliers`, `categories` and `invoices` has a `user_id`, and every query filters on
it. `llm_calls` keeps its rows when a user is deleted (`user_id` becomes NULL) so spending
history stays correct.

## Where state lives

PostgreSQL: everything durable, including the rate-limit counters and daily budgets. Process
memory: the per-user flood limiter and the cap on model calls in flight. The JWT is stateless
except for its `ver` claim, compared with `users.token_version`.
