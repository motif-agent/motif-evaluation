import json
from pathlib import Path

from motif.evaluation.contracts.case import EvaluationCase


def load_cases(path: Path) -> list[EvaluationCase]:
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    cases: list[EvaluationCase] = []
    for file in files:
        for number, line in enumerate(file.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                cases.append(EvaluationCase.model_validate(json.loads(line)))
            except ValueError as error:
                raise ValueError(f"{file.name}:{number}: {error}") from error
    ids = [c.case_id for c in cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate case ids: {duplicates}")
    return cases
