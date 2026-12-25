"""The same extraction sent twice at once is served once."""

import asyncio

import pytest

from invoice_api.services.idempotency import SingleFlight


async def test_the_same_key_runs_one_at_a_time():
    flight = SingleFlight()
    inside = 0
    peak = 0

    async def work():
        nonlocal inside, peak
        async with flight.guard(1, "h"):
            inside += 1
            peak = max(peak, inside)
            await asyncio.sleep(0.01)
            inside -= 1

    await asyncio.gather(*(work() for _ in range(6)))

    assert peak == 1


async def test_different_users_or_inputs_do_not_wait_for_each_other():
    flight = SingleFlight()
    inside = 0
    peak = 0

    async def work(user, digest):
        nonlocal inside, peak
        async with flight.guard(user, digest):
            inside += 1
            peak = max(peak, inside)
            await asyncio.sleep(0.02)
            inside -= 1

    await asyncio.gather(work(1, "a"), work(2, "a"), work(1, "b"))

    assert peak == 3


async def test_the_waiter_sees_what_the_first_one_stored():
    flight = SingleFlight()
    stored: dict[str, str] = {}
    model_calls = 0

    async def request() -> str:
        nonlocal model_calls
        async with flight.guard(1, "h"):
            if "h" in stored:  # the replay check
                return "replay"
            model_calls += 1
            await asyncio.sleep(0.01)  # the slow model call
            stored["h"] = "invoice"
            return "created"

    results = await asyncio.gather(request(), request(), request())

    assert sorted(results) == ["created", "replay", "replay"]
    assert model_calls == 1


async def test_nothing_is_left_behind_afterwards_even_after_an_error():
    flight = SingleFlight()

    with pytest.raises(RuntimeError):
        async with flight.guard(1, "h"):
            raise RuntimeError("boom")
    async with flight.guard(1, "h"):
        pass

    assert len(flight) == 0


async def test_a_cancelled_waiter_does_not_leak_or_block_the_others():
    flight = SingleFlight()
    release = asyncio.Event()

    async def holder():
        async with flight.guard(1, "h"):
            await release.wait()

    first = asyncio.create_task(holder())
    await asyncio.sleep(0)
    waiter = asyncio.create_task(holder())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await first

    assert len(flight) == 0
