import pytest

pytest.importorskip("motif.agent")

from collected_runs import (
    ANSWER_TEXT,
    CHECKED_BY_VERIFIER,
    DELIVERY_TEXT,
    SEARCH_ROUTE,
    collected_faq_run,
    faq_case,
)

from motif.evaluation.contracts.result import Status
from motif.evaluation.scoring.efficiency import agent_tool_steps
from motif.evaluation.scoring.retrieval import rank_metrics


async def test_search_responses_of_a_real_run_become_retrieval_evidence_in_call_order() -> None:
    result = await collected_faq_run()
    assert result.status is Status.SUCCEEDED
    assert [(e.kind, e.id, e.doc_id, e.text, e.score) for e in result.evidence] == [
        ("retrieval", "faq-2", "faq-2", DELIVERY_TEXT, 0.8),
        ("retrieval", "faq-1", "faq-1", ANSWER_TEXT, 0.7),
    ]


async def test_a_search_made_inside_verification_is_not_agent_evidence() -> None:
    result = await collected_faq_run()
    searches = [s for s in result.steps if s.name == SEARCH_ROUTE]
    assert len(searches) == 2
    assert [s.name for s in agent_tool_steps(result)] == [SEARCH_ROUTE]
    assert all(CHECKED_BY_VERIFIER not in e.text for e in result.evidence)


async def test_response_bodies_stay_out_of_the_audit_views() -> None:
    result = await collected_faq_run()
    dumped = " ".join(view.model_dump_json() for view in result.audit)
    assert ANSWER_TEXT not in dumped
    assert DELIVERY_TEXT not in dumped


async def test_retrieval_ranking_now_scores_a_collected_run() -> None:
    result = await collected_faq_run()
    case = faq_case(type="retrieval", relevant_docs=["faq-1"], k=2)
    assert rank_metrics(case, result)["mrr"] == 0.5
