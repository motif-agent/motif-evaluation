import hashlib
import json
from typing import Any

from motif.evaluation.contracts.case import EvaluationCase

# Why: a field left out must hash as it did before the field existed, or saved baselines stop matching.
UNHASHED_WHEN_ABSENT = frozenset(
    {
        "optional_dimensions",
        "expected_effects",
        "expected_denials",
        "forbidden_calls",
        "expected_applied",
        "expected_claims",
    }
)


class DatasetVersionMismatch(ValueError):
    pass


def hashed_fields(case: EvaluationCase) -> dict[str, Any]:
    fields = case.model_dump(mode="json", exclude={"dataset_version"})
    return {k: v for k, v in fields.items() if v is not None or k not in UNHASHED_WHEN_ABSENT}


def compute_dataset_version(cases: list[EvaluationCase]) -> str:
    canonical = json.dumps(
        sorted(
            (hashed_fields(c) for c in cases),
            key=lambda item: str(item["case_id"]),
        ),
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def verify_dataset(cases: list[EvaluationCase], expected: str | None) -> str:
    actual = compute_dataset_version(cases)
    if expected is not None and expected != actual:
        raise DatasetVersionMismatch(f"dataset version {actual} != expected {expected}")
    declared = {c.dataset_version for c in cases if c.dataset_version}
    if declared and declared != {actual}:
        raise DatasetVersionMismatch(f"cases declare {sorted(declared)} but content is {actual}")
    return actual
