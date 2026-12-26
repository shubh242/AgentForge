"""Shared execution controls for bounded in-process investigations."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from collections.abc import Awaitable
from collections.abc import Callable
from .domain import ExecutionBudget


class ExecutionCancelled(Exception):
    """Raised when the caller requests cooperative cancellation."""


@dataclass
class ExecutionControls:
    """One monotonic deadline and shared accounting for an investigation."""
    budget: ExecutionBudget
    cancellation_event: asyncio.Event | None = None
    clock: Callable[[], float] = time.monotonic
    deadline: float = field(init=False)
    model_turns: int = 0
    tool_calls: int = 0
    retries: int = 0
    evidence_characters: int = 0
    evidence_omitted: bool = False
    termination_reason: str | None = None

    def __post_init__(self):
        self.deadline = self.clock() + self.budget.deadline_seconds

    def remaining(self) -> float:
        return max(0.0, self.deadline - self.clock())

    def check(self) -> None:
        if self.cancellation_event is not None and self.cancellation_event.is_set():
            self.termination_reason = "cancelled"
            raise ExecutionCancelled("Execution cancelled")
        if self.remaining() <= 0:
            self.termination_reason = "timeout"
            raise TimeoutError("Investigation deadline exceeded")


async def await_with_controls(
    work: Awaitable,
    *,
    timeout_seconds: float,
    cancellation_event: asyncio.Event | None,
):
    """Wait for work while honouring timeout and cooperative cancellation."""
    task = asyncio.ensure_future(work)
    cancellation_task = None
    try:
        wait_for = {task}
        if cancellation_event is not None:
            cancellation_task = asyncio.create_task(cancellation_event.wait())
            wait_for.add(cancellation_task)
        done, _ = await asyncio.wait(wait_for, timeout=timeout_seconds,
                                     return_when=asyncio.FIRST_COMPLETED)
        if not done:
            task.cancel()
            raise TimeoutError("Execution timed out")
        if cancellation_task in done:
            task.cancel()
            raise ExecutionCancelled("Execution cancelled")
        return await task
    finally:
        if cancellation_task is not None:
            cancellation_task.cancel()
        if not task.done():
            task.cancel()


def bounded_text(value: str, maximum: int) -> tuple[str, bool]:
    if len(value) <= maximum:
        return value, False
    return value[:maximum], True
