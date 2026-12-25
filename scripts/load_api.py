"""Load test of the ordinary endpoints against a running server. No model is called.

    REQUESTS_PER_MINUTE_PER_USER=1000000 uv run uvicorn invoice_api.main:app   # test database
    uv run python -m scripts.load_api --url http://127.0.0.1:8000 --seconds 5

Registers a throwaway user, stores --invoices invoices, then sends each kind of request from
--clients connections at once for --seconds, and deletes the user at the end.
Never point it at a public deployment: it is a flood.
"""

import argparse
import asyncio
import statistics
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx2

PASSWORD = f"load-{uuid.uuid4()}"
LOCAL = {"127.0.0.1", "localhost", "::1"}


async def _prepare(client: httpx2.AsyncClient, invoices: int) -> int:
    email = f"load-{uuid.uuid4().hex[:10]}@example.com"
    account = {"email": email, "password": PASSWORD}
    (await client.post("/auth/register", json=account)).raise_for_status()
    login = await client.post("/auth/login", data={"username": email, "password": PASSWORD})
    login.raise_for_status()
    client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
    supplier = (await client.post("/suppliers", json={"name": "Load S.L."})).json()["id"]
    for start in range(0, invoices, 20):
        await asyncio.gather(
            *(_store(client, supplier, n) for n in range(start, min(start + 20, invoices)))
        )
    return supplier


async def _store(client: httpx2.AsyncClient, supplier: int, n: int | str) -> httpx2.Response:
    body = {
        "number": f"L-{n}",
        "supplier_id": supplier,
        "base_amount": "100.00",
        "tax_amount": "21.00",
        "total_amount": "121.00",
        "issue_date": f"2026-{1 + hash(n) % 12:02d}-15",
    }
    return await client.post("/invoices", json=body)


async def _measure(
    name: str, send: Callable[[], Awaitable[httpx2.Response]], clients: int, seconds: float
) -> None:
    latencies: list[float] = []
    statuses: Counter[int] = Counter()
    end = time.perf_counter() + seconds

    async def worker() -> None:
        while (started := time.perf_counter()) < end:
            response = await send()
            latencies.append((time.perf_counter() - started) * 1000)
            statuses[response.status_code] += 1

    await asyncio.gather(*(worker() for _ in range(clients)))
    cuts = statistics.quantiles(latencies, n=100)
    print(
        f"{name:<16}{len(latencies) / seconds:>8.0f} req/s  p50 {cuts[49]:>6.0f} ms  "
        f"p95 {cuts[94]:>6.0f} ms  p99 {cuts[98]:>6.0f} ms  {dict(statuses)}"
    )


async def main(url: str, clients: int, seconds: float, invoices: int) -> None:
    if urlsplit(url).hostname not in LOCAL:
        raise SystemExit("Refusing to flood a server that is not on this machine.")
    limits = httpx2.Limits(max_connections=clients)
    async with httpx2.AsyncClient(
        base_url=f"{url.rstrip('/')}/api/v1", limits=limits, timeout=30
    ) as client:
        supplier = await _prepare(client, invoices)
        print(f"{clients} connections, {seconds:g} s each, {invoices} invoices stored")
        cases: dict[str, Callable[[], Awaitable[httpx2.Response]]] = {
            "liveness": lambda: client.get("/health/live"),
            "list (20)": lambda: client.get("/invoices"),
            "search": lambda: client.get("/invoices", params={"q": "L-4"}),
            "summary": lambda: client.get("/invoices/summary"),
            "create": lambda: _store(client, supplier, uuid.uuid4().hex),
        }
        for name, send in cases.items():
            await _measure(name, send, clients, seconds)
        await client.request("DELETE", "/users/me", json={"password": PASSWORD})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--clients", type=int, default=20)
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--invoices", type=int, default=500)
    args = parser.parse_args()
    asyncio.run(main(args.url, args.clients, args.seconds, args.invoices))
