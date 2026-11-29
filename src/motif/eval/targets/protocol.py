from typing import Protocol

from motif.eval.contracts.case import EvaluationCase
from motif.eval.contracts.result import ExecutionResult


class TargetExecutor(Protocol):
    async def execute(self, case: EvaluationCase) -> ExecutionResult: ...
