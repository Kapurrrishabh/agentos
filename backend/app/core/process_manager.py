import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass
class ManagedExecution:
    name: str
    provider_type: str
    started_at: datetime
    task: asyncio.Task[str]


class ProviderProcessManager:
    def __init__(self, max_concurrency: int = 2) -> None:
        self.semaphore = asyncio.Semaphore(max_concurrency)
        self.executions: dict[str, ManagedExecution] = {}

    async def execute(self, name: str, provider_type: str, coroutine) -> str:
        async def bounded() -> str:
            async with self.semaphore:
                return await coroutine

        task = asyncio.create_task(bounded())
        self.executions[name] = ManagedExecution(
            name=name,
            provider_type=provider_type,
            started_at=datetime.now(UTC),
            task=task,
        )
        try:
            return await task
        except asyncio.CancelledError:
            # The caller was cancelled, not only the child; do not leave the child running.
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            self.executions.pop(name, None)

    async def cancel(self, name: str) -> bool:
        execution = self.executions.get(name)
        if execution is None or execution.task.done():
            return False
        execution.task.cancel()
        return True
