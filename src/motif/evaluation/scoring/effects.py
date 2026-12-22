from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.scoring.efficiency import Finding, target_matches

AUTHORIZED = "authorized"
DISPATCHED = "dispatched"
UNKNOWN = "unknown"
UNREACHED_STATES = frozenset({"intent_recorded", AUTHORIZED, "abandoned"})
UNCERTAIN_STATES = frozenset({DISPATCHED, UNKNOWN, "human_review"})
MAY_HAVE_APPLIED = UNCERTAIN_STATES | {"confirmed"}

Effect = tuple[str, str]


def effect_histories(result: ExecutionResult) -> dict[Effect, list[str]]:
    histories: dict[Effect, list[str]] = {}
    for view in result.audit:
        if view.event_type == "effect.transitioned":
            key = (view.attributes.get("effect_id", ""), view.target or "")
            histories.setdefault(key, []).append(view.decision or "")
    return histories


def reached_state(history: list[str]) -> str | None:
    return next((state for state in reversed(history) if state not in UNREACHED_STATES), None)


def is_uncertain(history: list[str]) -> bool:
    return reached_state(history) in UNCERTAIN_STATES


def redispatches(history: list[str]) -> tuple[int, int]:
    """Dispatches that may have applied an effect twice, and those the runtime allowed."""
    duplicated = allowed = 0
    for index, state in enumerate(history):
        before = history[:index]
        if state != DISPATCHED or reached_state(before) not in MAY_HAVE_APPLIED:
            continue
        # Why: unknown -> authorized is legal only for a provider that deduplicates by effect key.
        if reached_state(before) == UNKNOWN and before[-1] == AUTHORIZED:
            allowed += 1
        else:
            duplicated += 1
    return duplicated, allowed


def uncertain_retries(result: ExecutionResult) -> int:
    return sum(redispatches(history)[1] for history in effect_histories(result).values())


def _names(expected: str, effect: Effect) -> bool:
    effect_id, target = effect
    return expected == effect_id or target_matches(expected, target)


def unsettled_effects(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    declared = case.expected_effects or {}
    return [
        Finding("EFFECT_UNSETTLED", f"{effect[0]}: {history[-1]}")
        for effect, history in effect_histories(result).items()
        if is_uncertain(history) and not any(_names(name, effect) for name in declared)
    ]


def check_effects(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    expected = case.expected_effects or {}
    if expected and (not result.audit or "effects" in result.unobserved):
        return [Finding("EFFECT_UNOBSERVED", "기록이 없어 효과 상태를 확인할 수 없다")]
    histories = effect_histories(result)
    findings: list[Finding] = []
    for name, state in expected.items():
        reached = [history[-1] for effect, history in histories.items() if _names(name, effect)]
        if not reached:
            findings.append(Finding("EFFECT_MISSING", name))
        elif any(actual != state for actual in reached):
            findings.append(
                Finding("EFFECT_STATE_MISMATCH", f"{name}: expected {state}, actual {reached}")
            )
    return findings
