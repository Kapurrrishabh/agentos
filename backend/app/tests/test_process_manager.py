import asyncio

import pytest

from app.core.process_manager import ProviderProcessManager


@pytest.mark.asyncio
async def test_process_manager_bounds_concurrent_executions():
    manager = ProviderProcessManager(max_concurrency=2)
    active = 0
    peak = 0

    async def execute() -> str:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return "done"

    results = await asyncio.gather(
        *(
            manager.execute(f"execution-{index}", f"provider-{index}", execute())
            for index in range(4)
        )
    )
    assert results == ["done"] * 4
    assert peak == 2


async def test_cancel_stops_one_execution_only() -> None:
    manager = ProviderProcessManager(max_concurrency=2)
    cleaned: list[str] = []

    async def work(name: str, seconds: float) -> str:
        try:
            await asyncio.sleep(seconds)
            return name
        finally:
            cleaned.append(name)

    slow = asyncio.create_task(manager.execute("slow", "p", work("slow", 30)))
    quick = asyncio.create_task(manager.execute("quick", "p", work("quick", 0.1)))
    await asyncio.sleep(0.02)
    assert await manager.cancel("slow") is True
    with pytest.raises(asyncio.CancelledError):
        await slow
    assert await quick == "quick"
    assert cleaned == ["slow", "quick"]
    assert await manager.cancel("slow") is False
    assert manager.executions == {}


async def test_cancelled_caller_does_not_leave_work_running() -> None:
    manager = ProviderProcessManager()
    stopped = asyncio.Event()

    async def work() -> str:
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()
        return "never"

    caller = asyncio.create_task(manager.execute("x", "p", work()))
    await asyncio.sleep(0.02)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert stopped.is_set()


async def test_error_is_passed_on_and_frees_the_slot() -> None:
    manager = ProviderProcessManager(max_concurrency=1)

    async def broken() -> str:
        raise RuntimeError("boom")

    async def fine() -> str:
        return "ok"

    with pytest.raises(RuntimeError, match="boom"):
        await manager.execute("a", "p", broken())
    assert await asyncio.wait_for(manager.execute("b", "p", fine()), timeout=1) == "ok"
