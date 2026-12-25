# Contributing

## Setup

```bash
cp .env.example .env                                       # then fill in the secrets
uv sync
docker compose up -d db
docker compose exec db createdb -U invoice invoice_test   # once; the user from your .env
uv run alembic upgrade head
```

## Before you push

```bash
uv run ruff check . && uv run ruff format --check .
uv run ty check src scripts evals tests
uv run pytest -n 8 --dist worksteal                        # one test database per worker
uv run alembic upgrade head && uv run alembic check        # after any model change
for f in src/invoice_api/static/*.js; do node --check "$f"; done
```

The page can be smoke-tested in a real browser: start the server, then
`BASE_URL=http://127.0.0.1:8000 CHROME_BIN=<chrome> node scripts/e2e_smoke.mjs` (CI does this).

Never run `python -m evals.runner` casually: it calls the real model and costs money.

## Rules that tests enforce

- A change in behavior comes with a test; a bug fix with a regression test.
- Every route except the public ones needs authentication (`tests/test_api_contract.py`).
- Every table of user data is filtered by owner, with a cross-user test.
- Schema changes go through an Alembic migration, with named constraints from the model file.
- The page never builds markup from strings and every text it shows is in the
  `strings-*.js` of every language.
- Money is `Decimal`. Tests, evals and examples use synthetic data only.

## Commits and pull requests

Small, focused commits with a message that says *why*. A pull request needs a green CI and
should say how it was tested. See `docs/DECISIONS.md` before changing a design choice, and
update `docs/` and `CHANGELOG.md` when behavior changes.

Security issues: see `SECURITY.md`; do not open a public issue.
