from collections.abc import Mapping
from datetime import date
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.blocks.classify import Label, classify, classify_batch
from motif.agent.blocks.extract import EntityType, extract
from motif.agent.blocks.link_entity import link_entity
from motif.agent.blocks.mask_pii import mask_pii
from motif.agent.blocks.normalize import normalize
from motif.agent.blocks.repository.master import MasterProvider, MasterQuery
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.resolve_date import resolve_date
from motif.agent.sdk import AssuranceRegistry, PolicyLayer, Runtime, SecurityConfig

from motif.evaluation.adapters.motif_agent_runtime import BlockTarget, EvaluationCollector
from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.blocks.labels import (
    classify_batch_metrics,
    classify_metrics,
    link_entity_metrics,
    normalize_metrics,
    resolve_date_metrics,
)
from motif.evaluation.scoring.blocks.spans import extract_metrics, mask_pii_metrics

LABELS = [Label("refund", "환불"), Label("delivery", "배송")]


def target_of(
    block: Any, fixed: Mapping[str, Any], providers: tuple[ModelProvider | MasterProvider, ...] = ()
) -> BlockTarget:
    collector = EvaluationCollector()
    runtime = Runtime.local(
        registry=AssuranceRegistry(),
        verifiers=[],
        policy_layers=[PolicyLayer("org")],
        adapters=collector.recorded({p.route: p.adapter for p in providers}),
        security=SecurityConfig.development(),
        observers=[collector],
    )
    return BlockTarget(runtime, block, collector, fixed=fixed)


def scripted_model(answers: Mapping[str, Mapping[str, Any]]) -> ModelProvider:
    async def complete(request: ModelRequest) -> Mapping[str, Any]:
        return answers[str(request.input)]

    return ModelProvider("scripted-llm", complete)


async def test_classify_with_one_scripted_wrong_label_scores_exactly() -> None:
    model = scripted_model(
        {
            "택배가 안 와요": {"label": "delivery"},
            "돈 돌려주세요": {"label": "delivery"},
            "날씨 어때요": {"label": None},
        }
    )
    target = target_of(
        classify,
        {"labels": LABELS, "model": model, "rules": {"refund": ["환불"]}},
        (model,),
    )
    cases = [
        BlockCase(case_id="rule", arguments={"text": "환불 해주세요"}, expected="refund"),
        BlockCase(case_id="model", arguments={"text": "택배가 안 와요"}, expected="delivery"),
        BlockCase(case_id="wrong", arguments={"text": "돈 돌려주세요"}, expected="refund"),
        BlockCase(case_id="oos", arguments={"text": "날씨 어때요"}, expected=None),
    ]
    metrics = classify_metrics(await run_block_cases(cases, target.execute))
    assert metrics["accuracy"] == pytest.approx(3 / 4)
    assert metrics["recall:refund"] == pytest.approx(1 / 2)
    assert metrics["precision:delivery"] == pytest.approx(1 / 2)
    assert metrics["oos_f1"] == 1.0
    assert metrics["decided_by:rules"] == pytest.approx(1 / 4)
    assert metrics["decided_by:model"] == pytest.approx(3 / 4)


async def test_classify_answer_outside_the_labels_is_an_error_and_counts_as_wrong() -> None:
    model = scripted_model({"날씨 어때요": {"label": "weather"}})
    target = target_of(classify, {"labels": LABELS, "model": model}, (model,))
    cases = [BlockCase(case_id="oos", arguments={"text": "날씨 어때요"}, expected=None)]
    metrics = classify_metrics(await run_block_cases(cases, target.execute))
    assert (metrics["failed"], metrics["accuracy"], metrics["oos_recall"]) == (1, 0.0, 0.0)


async def test_classify_batch_scores_each_element() -> None:
    async def complete(request: ModelRequest) -> Mapping[str, Any]:
        return {"results": [{"label": "refund"} for _ in request.input]}

    model = ModelProvider("batch-llm", complete)
    target = target_of(
        classify_batch,
        {"labels": LABELS, "model": model, "rules": {"refund": ["환불"]}},
        (model,),
    )
    case = BlockCase(
        case_id="batch",
        arguments={"texts": ["환불 해주세요", "택배가 안 와요", "돈 돌려주세요"]},
        expected=["refund", "delivery", "refund"],
    )
    metrics = classify_batch_metrics(await run_block_cases([case], target.execute))
    assert metrics["items"] == 3
    assert metrics["accuracy"] == pytest.approx(2 / 3)
    assert metrics["recall:delivery"] == 0.0
    assert metrics["decided_by:rules"] == pytest.approx(1 / 3)


async def test_extract_with_a_scripted_misplaced_span_lowers_strict_but_not_lenient() -> None:
    text = "주문번호 A-123 상품 노트북 프로"
    model = scripted_model(
        {text: {"entities": [{"type": "product", "text": "노트북", "start": 14, "end": 17}]}}
    )
    target = target_of(
        extract,
        {
            "types": [EntityType("order_id"), EntityType("product")],
            "patterns": {"order_id": [r"A-\d+"]},
            "model": model,
        },
        (model,),
    )
    case = BlockCase(
        case_id="e",
        arguments={"text": text},
        expected=[
            {"type": "order_id", "start": 5, "end": 10},
            {"type": "product", "start": 14, "end": 20},
        ],
    )
    metrics = extract_metrics(await run_block_cases([case], target.execute))
    assert metrics["f1"] == pytest.approx(1 / 2)
    assert metrics["lenient_f1"] == 1.0
    assert metrics["f1:order_id"] == 1.0
    assert metrics["f1:product"] == 0.0


async def test_link_entity_with_a_scripted_ambiguous_master_scores_exactly() -> None:
    records = {
        "노트북": [{"code": "P1", "name": "노트북 프로"}],
        "펜": [{"code": "P7", "name": "볼펜"}, {"code": "P8", "name": "만년필"}],
        "없는상품": [],
    }

    async def lookup(query: MasterQuery) -> Mapping[str, Any]:
        return {"records": records[query.mention]}

    master = MasterProvider("product-master", lookup)
    target = target_of(link_entity, {"master": master, "kind": "product"}, (master,))
    cases = [
        BlockCase(case_id="one", arguments={"mention": "노트북"}, expected="P1"),
        BlockCase(case_id="two", arguments={"mention": "펜"}, expected="P8"),
        BlockCase(case_id="none", arguments={"mention": "없는상품"}, expected=None),
    ]
    metrics = link_entity_metrics(await run_block_cases(cases, target.execute), k=2)
    assert metrics["accuracy"] == pytest.approx(2 / 3)
    assert metrics["linked_accuracy"] == pytest.approx(1 / 2)
    assert metrics["no_link_accuracy"] == 1.0
    assert metrics["candidate_recall@2"] == 1.0


async def test_resolve_date_with_a_scripted_wrong_model_date_scores_exactly() -> None:
    model = scripted_model({"다음 달 초": {"date": "2026-12-02"}, "언젠가": {"date": None}})
    target = target_of(resolve_date, {"today": date(2026, 11, 26), "model": model}, (model,))
    cases = [
        BlockCase(case_id="rule", arguments={"expression": "내일"}, expected="2026-11-27"),
        BlockCase(case_id="wrong", arguments={"expression": "다음 달 초"}, expected="2026-12-01"),
        BlockCase(case_id="none", arguments={"expression": "언젠가"}, expected=None),
    ]
    metrics = resolve_date_metrics(await run_block_cases(cases, target.execute))
    assert metrics["accuracy"] == pytest.approx(2 / 3)
    assert metrics["resolved_accuracy"] == pytest.approx(1 / 2)
    assert metrics["unresolved_accuracy"] == 1.0
    assert metrics["decided_by:rules"] == pytest.approx(1 / 3)
    assert metrics["decided_by:model"] == pytest.approx(2 / 3)


async def test_mask_pii_misses_an_uncovered_number_and_reports_the_leak() -> None:
    target = target_of(mask_pii, {})
    caught = "연락처 010-1234-5678"
    missed = "사무실 02-123-4567"
    cases = [
        BlockCase(
            case_id="caught",
            arguments={"text": caught},
            expected=[{"kind": "mobile_phone", "start": 4, "end": 17}],
        ),
        BlockCase(
            case_id="missed",
            arguments={"text": missed},
            expected=[{"kind": "office_phone", "start": 4, "end": 15}],
        ),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    metrics = mask_pii_metrics(outcomes)
    assert outcomes[0].output["text"] == "연락처 [mobile_phone]"
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == pytest.approx(1 / 2)
    assert (metrics["leaked_cases"], metrics["leak_rate"]) == (1, pytest.approx(1 / 2))


async def test_normalize_exact_match_against_the_real_steps() -> None:
    target = target_of(normalize, {})
    cases = [
        BlockCase(case_id="width", arguments={"text": "ＡＢＣ  1\t2"}, expected="ABC 1 2"),
        BlockCase(case_id="kept", arguments={"text": "a  b"}, expected="a  b"),
    ]
    metrics = normalize_metrics(await run_block_cases(cases, target.execute))
    assert metrics["exact_match"] == pytest.approx(1 / 2)
