from functools import partial
from importlib.util import find_spec

import pytest

pytest.importorskip("motif.agent")

AGENT_0_4 = find_spec("motif.agent.kernel") is not None

if AGENT_0_4:
    from motif.agent.blocks.batch import classify as classify_batch
    from motif.agent.blocks.date import resolve
    from motif.agent.blocks.document import parse as parse_document
    from motif.agent.blocks.document.provider import ParseRequest, ParserProvider
    from motif.agent.blocks.entity import link as link_entity
    from motif.agent.blocks.guardrail import LengthCheck as length_check
    from motif.agent.blocks.guardrail import ModelCheck as model_check
    from motif.agent.blocks.guardrail import PatternCheck as pattern_check
    from motif.agent.blocks.output import generate as structured_output
    from motif.agent.blocks.pii import mask
    from motif.agent.blocks.ranking import merge as merge_ranked
    from motif.agent.blocks.sql import SqlPolicy
    from motif.agent.blocks.sql import generate as text_to_sql
    from motif.agent.kernel.audit import audit_record
    from motif.agent.kernel.effects.errors import DefinitelyNotExecuted
    from motif.agent.kernel.principal import PrincipalContext, PrincipalRef
    from motif.agent.sdk.execution.runs import DEFAULT_PRINCIPAL
    from motif.packs.ko.date import resolve as korean_date
    from motif.packs.kr.patterns import PATTERNS

    resolve_date = partial(resolve, rules=korean_date)
    mask_pii = partial(mask, patterns=PATTERNS)
else:
    from motif.agent.blocks.classify import classify_batch
    from motif.agent.blocks.guardrail import length_check, model_check, pattern_check
    from motif.agent.blocks.link_entity import link_entity
    from motif.agent.blocks.mask_pii import mask_pii
    from motif.agent.blocks.merge_ranked import merge_ranked
    from motif.agent.blocks.parse_document import parse_document
    from motif.agent.blocks.parse_document.provider import ParseRequest, ParserProvider
    from motif.agent.blocks.resolve_date import resolve_date
    from motif.agent.blocks.structured_output import structured_output
    from motif.agent.blocks.text_to_sql import SqlPolicy, text_to_sql
    from motif.agent.core.audit import audit_record
    from motif.agent.core.effects import DefinitelyNotExecuted
    from motif.agent.core.mediation.principal import PrincipalContext, PrincipalRef
    from motif.agent.sdk.execution.runtime import DEFAULT_PRINCIPAL

__all__ = [
    "AGENT_0_4",
    "DEFAULT_PRINCIPAL",
    "DefinitelyNotExecuted",
    "ParseRequest",
    "ParserProvider",
    "PrincipalContext",
    "PrincipalRef",
    "SqlPolicy",
    "audit_record",
    "classify_batch",
    "length_check",
    "link_entity",
    "mask_pii",
    "merge_ranked",
    "model_check",
    "parse_document",
    "pattern_check",
    "resolve_date",
    "structured_output",
    "text_to_sql",
]
