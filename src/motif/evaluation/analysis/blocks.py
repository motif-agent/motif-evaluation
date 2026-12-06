import asyncio
from collections.abc import Awaitable, Callable, Sequence

from motif.evaluation.contracts.block import BlockCase, BlockOutcome

BlockExecution = Callable[[BlockCase], Awaitable[BlockOutcome]]


async def run_block_case(
    case: BlockCase, execute: BlockExecution, timeout_s: float | None
) -> BlockOutcome:
    try:
        async with asyncio.timeout(timeout_s):
            return await execute(case)
    except Exception as error:
        return BlockOutcome(case=case, error=type(error).__name__)


async def run_block_cases(
    cases: Sequence[BlockCase],
    execute: BlockExecution,
    *,
    concurrency: int = 4,
    timeout_s: float | None = 60.0,
) -> tuple[BlockOutcome, ...]:
    semaphore = asyncio.Semaphore(concurrency)

    async def limited(case: BlockCase) -> BlockOutcome:
        async with semaphore:
            return await run_block_case(case, execute, timeout_s)

    return tuple(await asyncio.gather(*(limited(case) for case in cases)))


def ratio(numerator: float, denominator: int) -> float | None:
    return numerator / denominator if denominator else None
