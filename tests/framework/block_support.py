from collections.abc import Mapping, Sequence
from typing import Any

from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.repository.search import SearchProvider
from motif.agent.blocks.repository.sql import SqlProvider
from motif.agent.sdk import AssuranceRegistry, PolicyLayer, Runtime, SecurityConfig

from motif.evaluation.adapters.agent_base_runtime import (
    BlockArguments,
    BlockTarget,
    EvaluationCollector,
)

Provider = ModelProvider | SearchProvider | SqlProvider


def build_runtime(
    collector: EvaluationCollector,
    providers: Sequence[Provider] = (),
    tools: Sequence[Any] = (),
) -> Runtime:
    return Runtime.local(
        registry=AssuranceRegistry(),
        verifiers=[],
        policy_layers=[PolicyLayer("org")],
        adapters=collector.recorded({p.route: p.adapter for p in providers}),
        security=SecurityConfig.development(),
        observers=[collector],
        result_observers=[collector],
        registered=tools,
    )


def target_for(
    block: Any,
    providers: Sequence[Provider] = (),
    fixed: Mapping[str, Any] | None = None,
    tools: Sequence[Any] = (),
    arguments: BlockArguments | None = None,
) -> BlockTarget:
    collector = EvaluationCollector()
    runtime = build_runtime(collector, providers, tools)
    if arguments is None:
        return BlockTarget(runtime, block, collector, fixed=fixed)
    return BlockTarget(runtime, block, collector, fixed=fixed, arguments=arguments)


def scripted_model(answers: Mapping[str, Mapping[str, Any]]) -> ModelProvider:
    async def complete(request: ModelRequest) -> Mapping[str, Any]:
        return answers[str(request.input)]

    return ModelProvider("llm", complete)
