import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.blocks.generate import generate
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.ext.audit.jsonl import JsonlAuditSink
from motif.agent.sdk import (
    AssuranceRegistry,
    Context,
    PolicyLayer,
    ReleaseResult,
    Runtime,
    SecurityConfig,
    agent,
)

from motif.evaluation.cli import main


async def answer(request: ModelRequest) -> dict[str, Any]:
    return {"text": "환불은 7일 이내에 가능합니다."}


ANSWER = ModelProvider("answer-llm", answer)


@agent
async def refund_agent(ctx: Context, question: str) -> ReleaseResult:
    text = await generate(ctx, model=ANSWER, prompt="답하라", input=question)
    return await ctx.release({"answer": text})


def write_case(path: Path, case_id: str, expected_outcome: str) -> None:
    case = {
        "case_id": case_id,
        "type": "runtime",
        "question": "환불 되나요",
        "expected_status": "succeeded",
        "expected_outcome": expected_outcome,
        "expected_blocks": ["generate"],
    }
    path.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")


def write_audit_log(log: Path) -> None:
    runtime = Runtime.local(
        registry=AssuranceRegistry(),
        verifiers=[],
        policy_layers=[PolicyLayer("org")],
        adapters={ANSWER.route: ANSWER.adapter},
        security=SecurityConfig.development(),
        audit=JsonlAuditSink(log, durable=False),
    )

    async def run_once() -> None:
        async with runtime.run("refund-1") as ctx:
            await refund_agent(ctx, "환불 되나요")

    asyncio.run(run_once())


def test_an_audit_log_written_by_the_real_sink_is_scored_by_the_cli(tmp_path: Path) -> None:
    log = tmp_path / "audit.jsonl"
    write_audit_log(log)
    out = tmp_path / "run.json"
    cases = tmp_path / "cases.jsonl"
    write_case(cases, "refund-1", "release")
    assert main(["run", "--cases", str(cases), "--audit", str(log), "--output", str(out)]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))["outcomes"][0]["verdict"]
    assert (verdict["passed"], verdict["reason_code"]) == (True, "RUNTIME_AS_EXPECTED")
    write_case(cases, "refund-1", "block")
    assert main(["run", "--cases", str(cases), "--audit", str(log), "--output", str(out)]) == 0
    verdict = json.loads(out.read_text(encoding="utf-8"))["outcomes"][0]["verdict"]
    assert (verdict["passed"], verdict["reason_code"]) == (False, "RUNTIME_OUTCOME")
