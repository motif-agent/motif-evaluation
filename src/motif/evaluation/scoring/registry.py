from motif.evaluation.analysis.runner import Scorer
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.verdict import Verdict
from motif.evaluation.scoring.deterministic import score_default


class ScorerRegistry:
    def __init__(self) -> None:
        self._scorers: dict[str, Scorer] = {"default": score_default}

    def register(self, name: str, scorer: Scorer) -> None:
        if name in self._scorers:
            raise ValueError(f"scorer already registered: {name}")
        self._scorers[name] = scorer

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._scorers))

    def score(self, case: EvaluationCase, result: ExecutionResult) -> Verdict:
        name = case.evaluator or "default"
        scorer = self._scorers.get(name)
        if scorer is None:
            return Verdict.fail("UNKNOWN_EVALUATOR", evaluator=name)
        return scorer(case, result)
