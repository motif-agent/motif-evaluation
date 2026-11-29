import hashlib
import json

from motif.evaluation.contracts.case import EvaluationCase


class DatasetVersionMismatch(ValueError):
    pass


def compute_dataset_version(cases: list[EvaluationCase]) -> str:
    canonical = json.dumps(
        sorted(
            (c.model_dump(mode="json", exclude={"dataset_version"}) for c in cases),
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
