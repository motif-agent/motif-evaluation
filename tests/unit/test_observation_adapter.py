import json
from typing import Any

import pytest

from motif.evaluation.adapters.motif_agent import codes_in, to_execution_result, token_counts

RUN = "run-1"


def event(kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "event_type": kind,
        "timestamp": "2026-11-26T00:00:00+00:00",
        "run_id": RUN,
        "attributes": {},
        **fields,
    }


def encoded(value: Any) -> bytes:
    return json.dumps(value).encode()


@pytest.mark.parametrize(
    ("text", "codes"),
    [("", ()), ("a", ("a",)), ("a,b", ("a", "b")), ("a,,b,", ("a", "b"))],
)
def test_diagnostic_codes_are_split_from_the_audit_attribute(
    text: str, codes: tuple[str, ...]
) -> None:
    assert codes_in(text) == codes


@pytest.mark.parametrize(
    ("response", "counts"),
    [
        ({"usage": {"input_tokens": 3, "output_tokens": 4}}, (3, 4)),
        ({"usage": {"prompt_tokens": 5, "completion_tokens": 6}}, (5, 6)),
        ({"usage": {"input_tokens": 3}}, (3, None)),
        ({"usage": {"input_tokens": True, "output_tokens": -1}}, (None, None)),
        ({"usage": {"input_tokens": "3"}}, (None, None)),
        ({"usage": []}, (None, None)),
        ({"text": "no usage"}, (None, None)),
        ([1, 2], (None, None)),
    ],
)
def test_token_counts_accept_only_non_negative_integers(response: Any, counts: Any) -> None:
    assert token_counts(encoded(response)) == counts


def test_a_response_that_is_not_json_has_no_token_counts() -> None:
    assert token_counts(b"not json") == (None, None)


def test_verification_steps_carry_the_codes_of_the_audit_attribute() -> None:
    events = [
        event("run.started", agent_id="a"),
        event(
            "verification.completed",
            operation_id="v1",
            target="answer.grounded",
            decision="fail",
            attributes={"diagnostic_codes": "unsupported_claim,quote_mismatch"},
        ),
        event("verification.completed", operation_id="v2", target="x.y", decision="pass"),
        event("run.completed"),
    ]
    steps = [s for s in to_execution_result(events).steps if s.type == "verification"]
    assert [s.diagnostic_codes for s in steps] == [("unsupported_claim", "quote_mismatch"), ()]


def test_observations_attach_to_the_block_step_with_the_same_operation_id() -> None:
    events = [
        event("run.started", agent_id="a"),
        event("block.started", operation_id="b1", node_id="app.draft"),
        event("block.completed", operation_id="b1", node_id="app.draft"),
        event("block.started", operation_id="b2", node_id="app.other"),
        event("block.completed", operation_id="b2", node_id="app.other"),
        event("run.completed"),
    ]
    observations = [
        {"kind": "block", "operation_id": "b1", "value": {"x": 1}},
        {
            "kind": "release",
            "value": {"answer": "z"},
            "decision": "abstain",
            "reason_code": "r",
            "diagnostic_codes": ["c1"],
        },
    ]
    result = to_execution_result(events, observations=observations)
    draft, other = [s for s in result.steps if s.type == "block"]
    assert (draft.output, draft.output_observed) == ({"x": 1}, True)
    assert (other.output, other.output_observed) == (None, False)
    assert result.release is not None
    assert (result.release.candidate, result.release.decision) == ({"answer": "z"}, "abstain")
    assert (result.release.reason_code, result.release.diagnostic_codes) == ("r", ("c1",))


def test_without_a_release_observation_the_release_is_unknown() -> None:
    assert (
        to_execution_result([event("run.started", agent_id="a"), event("run.completed")]).release
        is None
    )
