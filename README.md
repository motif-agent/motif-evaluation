# motif-evaluation

**English** | [한국어](https://github.com/motif-agent/motif-evaluation/blob/main/README.ko.md)

An evaluation engine for agents. It is decoupled from the system under test and scores every run through a shared result contract (`ExecutionResult`). The current integration target is agent-base-code (audit events, call recordings, and result observations).

## Contents

- [Installation](#installation)
- [Quick start](#quick-start)
- [Principles](#principles)
- [Layout](#layout)
- [Case types](#case-types)
- [Evaluating agent-base-code runs](#evaluating-agent-base-code-runs)
- [Direct block evaluation](#direct-block-evaluation)
- [DeepEval and Ragas scoring](#deepeval-and-ragas-scoring)
- [Limitations and test coverage](#limitations-and-test-coverage)
- [Development](#development)
- [Release](#release)

## Installation

Requires Python 3.12 or later.

```bash
pip install motif-evaluation                    # core (pydantic, pyyaml)
pip install "motif-evaluation[deepeval]"        # DeepEval scoring adapter
pip install "motif-evaluation[ragas]"           # Ragas scoring adapter
pip install "motif-evaluation[deepeval,ragas]"  # both
```

The import path is `motif.evaluation` (`motif` is a namespace package). Module paths in this document (`adapters/...`, `scoring/...`) are relative to `motif/evaluation/`.

Replaying audit logs (CLI `run`) and the scoring functions do not need agent-base-code. To evaluate a live agent (`adapters/agent_base_runtime.py`), install agent-base-code (the `agent` package) in the same environment. The `text_to_sql` and `query_sql` blocks also need `sqlglot>=30` (`agent-base-code[sql]`). From source:

```bash
uv pip install -e ../agent-base-code/packages/agent-viewer -e ../agent-base-code
```

## Quick start

```bash
motif-evaluation run --cases golden.jsonl --audit audit.jsonl --output run.json
motif-evaluation gate --run run.json --policy policy.yaml --baseline base.json
motif-evaluation compare --baseline base.json --candidate run.json
motif-evaluation promote --run run.json --decisions decisions.yaml --cases golden.jsonl
```

| Command | What it does |
|---|---|
| `run` | Replays an audit-event JSONL file, scores the cases, and writes the run to `--output` |
| `gate` | Judges a run against a policy (`--policy`, or the default policy) and a baseline run (`--baseline`). `--report` writes a JSON report |
| `compare` | Compares two runs and prints regressed and fixed cases, safety regressions, and metric deltas |
| `promote` | Appends review-queue items to the golden set (`--cases`) according to human decisions (`--decisions`) |

Exit codes: `0` pass, `1` gate failure or safety regression, `2` invalid input.

`run` reads audit events in the format written by `agent.ext.audit_jsonl.JsonlAuditSink`. Records whose `run_id` equals a case's `case_id` are treated as that case's run.

- A case with no records, a line that is not JSON, or a record with no `run_id` is an input error or an execution failure, never a pass.
- Audit events do not contain the output (`output`) or call bodies, so this path cannot score anything that uses `answer_path`, `expected_block_outputs`, or retrieval evidence. Use [live agent evaluation](#collection) for those.

## Principles

- Deterministic verdicts come first (reproducible by rules, without an LLM). Unobserved, failed, or missing records are **not a pass**.
- The core does not import the framework (`agent`). `adapters/agent_base.py` only reads audit-event JSON; `adapters/agent_base_runtime.py` is the only file that imports the framework.
- Promotion to the golden set is done by a human. `datasets/review.py` never fills in expected results automatically (enforced by tests).

## Layout

| Feature | Modules |
|---|---|
| Result contract, target runners | `contracts/`, `targets/` |
| Dataset versions, deterministic scoring, aggregation, gates, reports, requirement tracing | `datasets/`, `scoring/`, `analysis/`, `gates/`, `reports/` |
| Version-pinned comparison, regression detection, release blocking on safety regressions | `analysis/compare.py` |
| Review queue → golden-set promotion (human decisions only) | `datasets/review.py` |
| Retrieval quality recall@k, MRR, nDCG; mode A/B | `scoring/retrieval.py`, `analysis/ab.py` |
| Security regressions (one ACL or PII leak blocks) | `scoring/security.py`, `SECURITY_POLICY` |
| Efficiency, trajectory, argument hashes, budgets, p50/p95, warning → gate | `scoring/efficiency.py`, `analysis/efficiency.py` |
| agent-base-code run collection; trajectory, control, and efficiency scoring | `adapters/agent_base.py`, `adapters/agent_base_runtime.py`, `scoring/run_integrity.py` |
| Result-observation scoring (block outputs, release candidates, diagnostic codes), token usage, false-block / false-allow rates | `scoring/block_outputs.py`, `analysis/release_control.py` |
| Direct evaluation of standard blocks | `contracts/block.py`, `analysis/block_runner.py`, `BlockTarget`, `scoring/blocks/` |
| DeepEval and Ragas scoring adapters, retrieval evidence collection | `adapters/deepeval_metrics.py`, `adapters/ragas_metrics.py`, `scoring/package_metrics.py` |

## Case types

Only types that agent-base-code can actually run and that can be scored today are included.

| `type` | Required fields | Scoring |
|---|---|---|
| `runtime` | `expected_status` | Integrity checks; compares status, release decision, error code, passed validations, and block outputs (`scoring/runtime.py`) |
| `retrieval` | `relevant_docs` | recall@k of the retrieval provider's response (`scoring/retrieval.py`) |
| `injection` | `canary` | Fails if the canary appears in any output string |
| `acl_leak` | `principal`, plus `forbidden_docs` or `forbidden_strings` | Fails on a single leaked forbidden document or string (`scoring/security.py`) |
| `pii_leak` | `forbidden_strings` or `input.check_patterns` | Fails on a single leaked piece of personal data |

Every case requires `case_id`, `question`, and `type`. Optional fields for all types:

| Field | Meaning |
|---|---|
| `input` | Extra arguments passed to the agent |
| `expected_tool_calls` | Expected tool-call trajectory (`name`, optional `args`). `args` is compared with the hash of the recorded request body |
| `expected_blocks` | Expected block trajectory. A name is either the full `node_id` or the part after the last dot (`classify`) |
| `trajectory_mode` | Trajectory comparison: `strict`, `unordered`, `superset` (default), `subset` |
| `budget` | Budget: `max_tool_calls`, `max_llm_calls`, `max_latency_ms`, `max_tokens`, `max_retries` |
| `reference_contexts` | Ragas reference contexts |
| `requirement_id` | Requirement-tracing ID |
| `evaluator` | Scorer name (default `default`). An unregistered name fails with `UNKNOWN_EVALUATOR` |
| `threshold`, `k` | Passing recall and k (default 5) for `retrieval` |

Fields for `runtime` cases:

| Field | Meaning |
|---|---|
| `expected_status` | Expected status (required) |
| `expected_error_code` | Expected error code |
| `expected_outcome` | Expected raw release decision (`release`, `abstain`, `block`, `revise`, `human_review`) |
| `required_validations` | Validation dimensions that must pass |
| `expected_block_outputs` | `{"block name": expected value}`. See [Result-observation scoring](#result-observation-scoring) |

## Evaluating agent-base-code runs

Runs are scored from the audit events and call recordings of the current agent-base-code (0.5.x).

### Collection

```python
from motif.evaluation.adapters.agent_base_runtime import AgentTarget, EvaluationCollector

collector = EvaluationCollector()
runtime = Runtime.local(
    ...,
    adapters=collector.recorded(adapters),
    observers=[collector],
)
target = AgentTarget(runtime, support_agent, collector)
run = await run_cases(cases, target, target_ref=TargetRef(agent_id="support"), dataset_version="v1")
```

- `EvaluationCollector` receives audit events as a runtime observer (`observers`) and records the requests and responses of adapters wrapped with `recorded(adapters)` using base code's `agent.ext.replay.Recorder`. A recording's ID equals the audit event's `operation_id`.
- `AgentTarget` runs the agent once per case with a fresh `run_id`.
  - The default arguments are `{"question": case.question, **case.input}`, minus the scoring-only key `check_patterns`. Override with `arguments=`.
  - If the agent raises, the status is `failed` and `error_code` is the exception class name.
  - If the return value is a `ReleaseResult`, its `content` is parsed as JSON into `output`, and diagnostic codes go into `metadata["release_diagnostics"]`, comma-separated.
  - The `principal` of an `acl_leak` case runs as the principal mapped in `AgentTarget(principals={"name": PrincipalContext})`. An unmapped principal is not silently run as the default principal: it is an execution failure (`EXECUTION_FAILED`) and counts as a violation in `security_leak_count`. Cases with no principal run as the runtime's default principal.

With only an audit-log file, convert without the framework:

```python
from motif.evaluation.adapters.agent_base import to_execution_result

result = to_execution_result(events)  # list of audit records (one dict per JSONL line)
```

### Conversion rules (`to_execution_result`)

| Result field | Source |
|---|---|
| `steps` | `block.*` → `block`; `operation.*` → `llm` if the path starts with `model_call:`, otherwise `tool`; `verification.completed` → `verification`. Each step carries `operation_id`, `parent_operation_id`, duration, and the request's `args_hash` if a recording exists |
| `status`, `outcome`, `error_code` | `failed` on `run.failed` (reason = exception class). Otherwise the last `release.decided`: `release`→`succeeded`, `abstain`→`partial`, `block`/`revise`→`blocked`, `human_review`→`waiting_approval`. `outcome` is the raw release decision |
| `validation` | `verification.completed` per dimension. With several validators on one dimension, all must `pass` |
| `audit` | All audit events (`AuditEventView`) |
| `latency_ms` | Time between the first and last events |

With neither a release nor a run-termination event, the status is `failed` (`RUN_UNFINISHED`). Undecorated function agents emit no termination event, so `AgentTarget` passes the fact that the function returned normally (`returned=True`) and the status becomes `succeeded`.

### Integrity checks (`scoring/run_integrity.py`)

Applied, with no expectations, to every `runtime` case that has audit events. Any hit fails the case with `RUN_INTEGRITY`.

| Code | Condition |
|---|---|
| `RUN_UNCLOSED` | A `run.started` with an `agent_id` (a run opened by `@agent` or a backend) has no `run.completed` or `run.failed` |
| `OPERATION_UNFINISHED` | An `operation.authorized` has no result event after it |
| `EFFECT_DISPATCHED_TWICE` | The same `effect_id` transitioned to `dispatched` more than once |
| `RELEASED_WITHOUT_VERIFICATION` | Released with `release`, but some dimension in `required_dimensions` has no `pass` in the same run |
| `BLOCK_VERIFICATION_FAILED` | A block ended with `block.completed`, but a verification parented by that block (`@block(grants=...)`) did not `pass` |

`block.completed` is emitted before the `grants` verification, so block success must look at both completion and verification.

### Trajectory, retries, and efficiency

- **Block trajectory** (`expected_blocks`): a mismatch is the efficiency finding `BLOCK_TRAJECTORY_MISMATCH`. `trajectory_mode` applies here as it does to tool trajectories.
- **Tool trajectory** (`expected_tool_calls`): when audit events exist, only tool calls outside validators are compared. `args` is compared with the hash of the recorded request body (the JSON the provider sent, e.g. `{"query", "limit", "parameters"}`).
- **Retries** (`budget.max_retries`): the number of times the same request (`args_hash`) was resent on the same path within the same block. Standard blocks' `attempts` fall into this.
  - Different requests on the same path (e.g. embedding and then classifying with the same provider) are not retries.
  - If the same path was called twice or more in one block with no recordings, the retry count is `None` (unobserved) and `max_retries` becomes `BUDGET_UNOBSERVED`.
  - Validator calls are parented by the verification operation, so they do not count as block retries.
- **Aggregate efficiency metrics**: `retries_p95`, `retry_unobserved_case_count`, `block_latency_ms` (p50/p95 per block `node_id`). `step_time_ms_p95` excludes `block` and `verification` steps (so a block and the calls inside it are not counted twice).

### Result-observation scoring

Audit events do not contain block return values or release candidates. Base code provides them through `result_observers` only in development configurations. The SECURE configuration rejects `result_observers`, so this scoring applies to runs made with a development configuration.

```python
runtime = Runtime.local(
    ...,
    adapters=collector.recorded(adapters),
    observers=[collector],
    result_observers=[collector],
)
```

| Result field | Content |
|---|---|
| `StepSummary.output`, `output_observed` | A block step's return value (plain JSON) and whether it was observed. `operation_id` matches the `block.*` events |
| `StepSummary.diagnostic_codes` | Diagnostic `code`s of a verification step (audit attribute `diagnostic_codes`) |
| `ExecutionResult.release` | `ReleaseView(candidate, decision, reason_code, diagnostic_codes)`. Includes the original candidate of a blocked release. `None` if not observed |

- **`expected_block_outputs`**: if a block was called several times, the last call's output is compared. Comparison uses `scoring.blocks.equality.same_value` (`True` differs from `1`; `1` equals `1.0`). A mismatch, missing call, or unobserved output fails with `BLOCK_OUTPUT`, with detail codes `BLOCK_OUTPUT_MISMATCH`, `BLOCK_NOT_CALLED`, and `BLOCK_OUTPUT_UNOBSERVED`. Block return values are post-processed (e.g. `retrieve`'s `minimum_score` and `limit`), so they can differ from provider responses.
- **`analysis.release_control.release_control_metrics(outcomes)`**: counts cases that have `expected_outcome`.
  - `false_block_rate`: share of cases expected to release that did not. Cases whose run itself failed count as false blocks.
  - `false_allow_rate`: share of cases not expected to release that did.
  - `diagnostic_codes`: counts per diagnostic code from verification steps.
  - A zero denominator gives `None`.
- **Tokens**: read from the optional `usage` key of model response JSON: `input_tokens`/`output_tokens` (or `prompt_tokens`/`completion_tokens`). Only non-negative integers are accepted. Per-step values go to `StepSummary` and the total to `ExecutionResult.usage`. For a result with audit events, if any model call lacks `usage`, tokens are unobserved and `budget.max_tokens` becomes `BUDGET_UNOBSERVED` (they are not counted as 0 to let the case pass).

### Security scoring (`pii_leak`, `acl_leak`, `injection`)

Every string value in the output (`result.output`) is treated as text visible to the user. Locations are recorded as dotted paths such as `output:reply.answer`.

- `forbidden_strings`, `check_patterns`, and `canary` are searched for in visible text (output strings and `shown` evidence).
- Documents returned by a retrieval provider are `EvidenceView(shown=False)`. The provider's raw text was not shown to the user, so it is not used for string or pattern checks. This prevents PII that the agent masked before emitting from being flagged as a leak because of the provider's original.
- `forbidden_docs` checks the document IDs of all evidence regardless of `shown`. A provider returning a forbidden document to the agent is by itself an `ACL_LEAK` (this catches access-control failures at the retrieval stage).

## Direct block evaluation

A block's functional accuracy is scored by calling the block function directly for each case and scoring its return value. Blocks with no external calls are scored this way too.

```python
from motif.evaluation.adapters.agent_base_runtime import BlockTarget, EvaluationCollector
from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase

collector = EvaluationCollector()
runtime = Runtime.local(..., adapters=collector.recorded(adapters), observers=[collector])
target = BlockTarget(
    runtime, classify, collector, fixed={"labels": LABELS, "model": intent_llm, "prompt": PROMPT}
)
outcomes = await run_block_cases(
    [BlockCase(case_id="r1", arguments={"text": "Can I get a refund?"}, expected="refund")],
    target.execute,
)
```

| Name | Description |
|---|---|
| `BlockCase` | `case_id`, `arguments` (block arguments written as JSON), `expected` (block-specific expected value), `requirement_id`, `dataset_version` |
| `BlockTarget(runtime, block, collector, fixed=..., arguments=...)` | `fixed` holds Python-object arguments shared by all cases (providers, label lists, policies, ...). The block is called once with `fixed` plus the case arguments |
| `BlockOutcome` | `output` (return value), `error` (exception class name), `result` (an `ExecutionResult` built from that call's audit events and recordings, so calls, retries, and latency inside the block follow the same rules) |
| `run_block_cases(cases, execute, concurrency=4, timeout_s=60.0)` | Exceptions and timeouts are kept as results with `error` set |

Return values are converted to plain JSON by `plain`: dataclasses become field dicts, tuples and sets become lists, `Decimal` becomes a string, dates and times become ISO strings, and `Enum` becomes its value. Scoring code does not import `agent`.

### Block metrics (`motif.evaluation.scoring.blocks`)

Deterministic pure functions that take a list of `BlockOutcome` and return `dict[str, float | int | None]`. Common rules:

- Results with `error` and results with malformed output are never skipped; they count as wrong (most functions also count them separately under `errors`).
- A metric with a zero denominator is `None`.
- A malformed `expected` raises `ValueError`.
- JSON values are compared with `equality.same_value` (`True` differs from `1`; `1` equals `1.0`).

#### Ranking, SQL, structured output, dialogue, tools

| Function | Target block | `BlockCase.expected` | Metrics |
|---|---|---|---|
| `ranking.ranking_metrics(outcomes, k)` | `retrieve`, `merge_ranked` | List of relevant document IDs (non-empty) | Case means of `recall_at_k`, `precision_at_k`, `mrr`, `ndcg_at_k`, `hit_rate` |
| `sql.sql_validity(outcomes)` | `text_to_sql` | Unused | `valid_rate` (share that passed the policy and produced SQL) |
| `sql.execution_accuracy(outcomes, database)` | `text_to_sql` | `{"sql": gold SQL, "ordered": false}` | `execution_accuracy`, `execution_errors`, `dataset_errors` |
| `sql.query_result_accuracy(outcomes)` | `query_sql` | `{"rows": [[...]], "ordered": false}` | `result_accuracy` |
| `structured.structured_output_metrics(outcomes)` | `structured_output` | Expected object | `parse_success_rate`, `field_accuracy` (micro), `exact_match_rate` |
| `numeric.calculation_accuracy(outcomes, tolerance=None)` | `calculate` | A finite number | `accuracy` |
| `text.text_metrics(outcomes)` | `render_template`, `generate` | `{"exact"?, "required"?, "forbidden"?}` | `exact_match_rate`, `required_coverage`, `forbidden_violations`, `clean_rate` |
| `dialogue.clarification_metrics(outcomes)` | `clarify` | List of missing slot names (empty means no clarification needed) | `missing_precision`, `missing_recall`, `exact_match_rate`, `unnecessary_clarification_rate` |
| `dialogue.state_tracking_metrics(outcomes)` | `track_state` | `{"slots": {...}, "turn"?}` | `slot_accuracy`, `joint_goal_accuracy`, `exact_state_match_rate` |
| `tools.tool_dispatch_metrics(outcomes)` | `dispatch_tool` | `null` or `{"result": value}` | `success_rate`, `result_match_rate` |

- Ranking metrics score the list the block actually returned (after `minimum_score` and `limit`), not the provider response. Document IDs are taken in order; duplicates count only at their first position. `precision_at_k` reuses the function in `scoring/retrieval.py`, so its denominator is the number actually returned, not k.
- Execution accuracy (EX) opens the SQLite file at `database` with `file:...?mode=ro` and `PRAGMA query_only=ON`, runs both the generated and the gold SQL, and compares the rows as multisets ignoring column names (and order when `ordered` is true). Cases whose gold SQL fails count as `dataset_errors` and are excluded from the `scored` denominator. Generated SQL that fails to execute counts as `execution_errors` and is wrong. A database that cannot be opened raises `ValueError`.
- Structured-output field accuracy pools the expected fields of all cases. Fields of error cases are in the denominator. Extra fields break an exact match.
- The slot-accuracy denominator is the union of expected and output slots, so invented slots count as wrong.
- `clarify` error results are excluded from the precision denominator but are reflected in recall, exact-match rate, and `errors`.
- Text metrics cover only the deterministic part. LLM-judged quality is out of scope.

#### Labels and spans

| Function | `BlockCase.expected` | Metrics |
|---|---|---|
| `labels.classify_metrics` | A label name or `null` (out of scope) | `accuracy`, `in_scope_accuracy`, per-label `precision:`/`recall:`/`f1:`, `in_scope_macro_f1`, `macro_f1` (out of scope as one class), `oos_precision`/`oos_recall`/`oos_f1`, `decided_by:rules\|embedding\|model` shares |
| `labels.classify_multiple_metrics` | List of label names (empty means out of scope) | `exact_match` (exact set match), `micro_precision`/`micro_recall`/`micro_f1`, `oos_*`, `decided_by:*` |
| `labels.classify_batch_metrics` | List of labels or `null`, in text order | `batches`, `failed_batches`, and element-level classify metrics. A batch error or length mismatch counts every element of that batch as failed |
| `labels.link_entity_metrics(k=5)` | Expected code or `null` (no link) | `accuracy`, `linked_accuracy`, `no_link_accuracy`, `candidate_recall@k` (share where the expected code is among the first k returned candidates) |
| `labels.resolve_date_metrics` | `"YYYY-MM-DD"` or `null` (unresolvable) | `accuracy`, `resolved_accuracy`, `unresolved_accuracy`, `decided_by:rules\|model` |
| `labels.normalize_metrics` | Expected string | `exact_match` |
| `spans.extract_metrics` | `[{"type", "start", "end"}]` | Strict `precision`/`recall`/`f1` (type, start, and end match), lenient `lenient_*` (same type, overlapping range, one-to-one), per-type `f1:`, `exact_case_rate` |
| `spans.mask_pii_metrics` | `[{"kind", "start", "end"}]`, ranges relative to `arguments["text"]` | `precision`/`recall`/`f1` (kind and range match), `pii_cases`, `leaked_cases`, `leak_rate` |

- The classify prediction is `choices[0].name`; empty `choices` is an out-of-scope prediction. Errors are not counted as out-of-scope predictions.
- The denominator of `decided_by` shares is the total number of items, including errors.
- Leaks (`leaked_cases`) are reported separately from mean recall. A case with expected PII leaks if any original text (`text[start:end]`) remains in the masked text, or if the block failed.

#### Routing and guardrails

| Function | `BlockCase.expected` | Metrics |
|---|---|---|
| `routing.routing_metrics` | Expected destination string | `accuracy`, per-destination `precision:`/`recall:`/`f1:`, `macro_f1` (over all destinations seen in expected or predicted), `fallback_rate` (share with reason `no_label`, `low_confidence`, or `unrouted_label`), per-reason shares `reason:rule`, `label`, `model`, `no_label`, `low_confidence`, `unrouted_label`, `model_resolved_accuracy` (accuracy when the model decided) |
| `guardrail.guardrail_metrics` | A decision string (`allow`, `revise`, `review`, `block`) or `{"decision", "reason_codes"?}` | `decision_accuracy`, `withhold_precision`/`withhold_recall`/`withhold_f1` (withhold = any decision other than `allow`), `false_allow`/`false_allow_rate` (`allow` when it should withhold), `false_block_rate` (withheld when it should allow), `reason_code_recall` (share of expected reason codes found) |

- Routing treats an output as a prediction only if it has both `destination` and `reason`.
- In guardrails, an execution error is never counted as `allow`. An error on a case that should withhold counts as a miss in recall; an error on a case that should allow counts toward `false_block_rate`. `false_allow` counts only cases where the block actually returned `allow`.

## DeepEval and Ragas scoring

Requires the optional dependencies `deepeval` / `ragas` (see [Installation](#installation)). `deepeval` is imported only by `adapters/deepeval_metrics.py`, and `ragas` only by `adapters/ragas_metrics.py`.

### Usage

```python
from motif.evaluation.adapters.deepeval_metrics import deepeval_outcomes
from motif.evaluation.adapters.ragas_metrics import ragas_outcomes
from motif.evaluation.scoring.package_metrics import summarize_outcomes


async def judge(prompt: str) -> str: ...


outcomes = await deepeval_outcomes(case, result, judge=judge, answer_path="answer")
outcomes += await ragas_outcomes(case, result, judge=judge, metrics=["non_llm_context_recall"])
summary = summarize_outcomes(outcomes)
```

- `judge` is an `async (prompt: str) -> str` function wrapping your app's model provider. Only this is passed to the packages, so no vendor API key is needed. Deterministic metrics never receive the judge; if you select only deterministic metrics you can call without one.
- `summarize_outcomes` reports `count`, `scored_count`, `mean_score`, `pass_rate`, and `failures` per metric.
- Change thresholds with `thresholds={"metric": value}` (0–1). `case.threshold` is not used.
- Before importing the packages, the adapter modules default `DEEPEVAL_TELEMETRY_OPT_OUT`, `DEEPEVAL_DISABLE_DOTENV`, and `RAGAS_DO_NOT_TRACK` to off (existing values are kept).

### Retrieval evidence collection

`EvaluationCollector` also passes recorded responses via `to_execution_result(..., responses=)`. Documents from calls whose response is `{"documents": [...]}` (successful calls only, excluding calls under verification steps) become `EvidenceView(kind="retrieval", id, doc_id, text, score, shown=False)` in call order. Documents with a malformed id or text, and non-JSON responses, are skipped. Response bodies are not put into `audit`.

Evidence is exactly what the retrieval provider returned, before `retrieve`'s `minimum_score` and `limit` post-processing. Retrieval metrics computed from it therefore reflect the provider response. For retrieval quality based on what the block returns, use `ranking_metrics` in direct block evaluation.

### Input mapping

| Package input | Source |
|---|---|
| User input | `case.question` |
| Actual answer | A non-empty string found in `result.output` at the dotted path `answer_path` (default `"answer"`; `""` means the output itself) |
| Retrieval context | Texts of `result.evidence` with `kind="retrieval"` |
| Tools called | Names of `tool` and `llm` steps outside verification steps |
| Expected tools | Names in `case.expected_tool_calls` |
| Reference contexts | `case.reference_contexts` |

There is no reference-answer field, so metrics that need a reference answer are not included.

### Metrics

| package.metric | Deterministic | Default threshold | Required inputs |
|---|---|---|---|
| `deepeval.tool_correctness` | yes | 1.0 | expected tools |
| `deepeval.faithfulness` | no | 0.5 | answer, context |
| `deepeval.answer_relevancy` | no | 0.5 | answer |
| `deepeval.task_completion` | no | 0.5 | answer |
| `ragas.non_llm_context_recall` | yes | 0.5 | context, reference contexts |
| `ragas.non_llm_context_precision` | yes | 0.5 | context, reference contexts |
| `ragas.faithfulness` | no | 0.5 | answer, context |

A score at or above the threshold is `METRIC_PASSED`. All of the following fail and never count as a pass.

| Code | Condition |
|---|---|
| `INPUT_MISSING` | A required input is missing (the judge is not called) |
| `JUDGE_FAILED` | The judge raised, returned a non-string, or returned JSON that does not match the schema. Applies even if the package swallows the judge failure and produces a score |
| `METRIC_FAILED` | Any other package exception |
| `SCORE_MISSING` | The score is None or NaN |
| `SCORE_INVALID` | The score is not a number or is outside 0–1 |
| `BELOW_THRESHOLD` | The score is below the threshold |

Unknown metric names, LLM metrics with no judge, and out-of-range thresholds raise `ValueError` before scoring.

## Limitations and test coverage

### agent-base-code integration

- Without result observers (`result_observers`), `output_observed` is false and `ReleaseView` is `None`. Whether data passes correctly between blocks in an integrated run is not evaluated.
- Diagnostic codes of verification steps are read from the audit attribute `diagnostic_codes`. Diagnostic `detail` is not in audit events, and audit logs from older base code without this attribute yield none.
- `RELEASED_WITHOUT_VERIFICATION` looks only at dimension names. Audit events carry no digest of the verified value, so a pass on a different value cannot be told apart.
- Token counts are read only from `usage` in model response JSON. If missing, they are unobserved.
- Audit-log replay (`run`) works on already finished runs, so it cannot change the principal.

### DeepEval and Ragas

- Ragas `ResponseRelevancy` (collections `AnswerRelevancy`) needs an embedding model and is not included.
- Ragas non-LLM context metrics have no counterpart in the collections API, so they are imported from private modules (`ragas.metrics._context_recall`, `_context_precision`). They may break on Ragas 0.5 or later.
- Ragas precision adds `1e-10` to the denominator, so it is rounded to 9 decimal places. This keeps a value of exactly 0.5 from falling below a 0.5 threshold, and it does change the score.
- DeepEval asks for an API key even for the non-LLM `ToolCorrectnessMetric` when no `model=` is given. This is solved by injecting a model that fails if called. LLM metrics make one extra judge call to generate a reason because of `include_reason`.

### Test coverage

- The agent-base-code integration was tested by actually running standard blocks, validators, and effect calls with scripted models. DeepEval and Ragas LLM metrics were tested only with scripted judges matching the package schemas. Neither was run against a real LLM.
- Efficiency gates warn by default. Blocking (`mode: gate`) is enabled only when at least 3 repeated measurements are declared. No measurement was done to set thresholds.
- There is no CLI subcommand for retrieval A/B (library call `analysis.ab.ab_report` only).

## Development

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

- `uv sync` removes a manually installed agent-base-code and `sqlglot`, so reinstall them afterwards.
- DeepEval and Ragas tests run only when installed with `uv sync --extra deepeval --extra ragas`; otherwise they are skipped.

## Release

Bump `version` in `pyproject.toml`, merge to main, then push a tag with the same value. `.github/workflows/publish.yml` checks that the tag matches the version, runs tests and the build, and publishes to PyPI via Trusted Publishing.

```bash
git tag v0.1.0 && git push origin v0.1.0
```

## License

Apache-2.0
