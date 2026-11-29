from typing import Protocol

from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult


class TargetExecutor(Protocol):
    async def execute(self, case: EvaluationCase) -> ExecutionResult: ...
