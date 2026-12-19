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
