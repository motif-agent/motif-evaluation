from typing import Any

from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.contracts.run import EvaluationRun

RETRIEVAL_METRICS = ("retrieval_recall_at_k", "retrieval_mrr", "retrieval_ndcg_at_k")


class ABRefused(ValueError):
    pass


def ab_report(
    runs: dict[str, EvaluationRun], metrics: tuple[str, ...] = RETRIEVAL_METRICS
) -> dict[str, Any]:
    if len(runs) < 2:
        raise ABRefused("need at least two runs")
    versions = {run.dataset_version for run in runs.values()}
    if len(versions) != 1:
        raise ABRefused(f"dataset versions differ: {sorted(versions)}")
    summaries = {label: summarize(run) for label, run in runs.items()}
    base_label = next(iter(runs))
    rows: list[dict[str, Any]] = []
    for metric in metrics:
        base = summaries[base_label].get(metric)
        row: dict[str, Any] = {
            "metric": metric,
            "values": {name: s.get(metric) for name, s in summaries.items()},
        }
        row["delta_vs_" + base_label] = {
            label: (None if base is None or s.get(metric) is None else s[metric] - base)
            for label, s in summaries.items()
            if label != base_label
        }
        rows.append(row)
    return {"dataset_version": versions.pop(), "baseline": base_label, "rows": rows}


def ab_markdown(report: dict[str, Any]) -> str:
    labels = list(report["rows"][0]["values"])
    lines = [
        f"# 검색 A/B — 데이터셋 {report['dataset_version']} (기준 {report['baseline']})",
        "",
        "| 지표 | " + " | ".join(labels) + " |",
        "|---|" + "---|" * len(labels),
    ]
    for row in report["rows"]:
        values = row["values"]
        cells = ["-" if values[name] is None else f"{values[name]:.3f}" for name in labels]
        lines.append(f"| {row['metric']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
