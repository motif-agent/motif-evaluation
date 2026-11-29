# motif-evaluation

[English](https://github.com/motif-agent/motif-evaluation/blob/main/README.md) | **한국어**

에이전트 평가 엔진. 실행 대상과 분리되어 있고, 공통 결과 계약(`ExecutionResult`)으로 채점한다. 현재 연동 대상은 agent-base-code(감사 이벤트·호출 녹화본·결과 관측값)다.

## 목차

- [설치](#설치)
- [빠른 시작](#빠른-시작)
- [원칙](#원칙)
- [구성](#구성)
- [케이스 유형](#케이스-유형)
- [agent-base-code 실행 평가](#agent-base-code-실행-평가)
- [블록 직접 호출 평가](#블록-직접-호출-평가)
- [DeepEval·Ragas 채점](#deepevalragas-채점)
- [한계와 검증 범위](#한계와-검증-범위)
- [개발](#개발)
- [배포](#배포)

## 설치

Python 3.12 이상이 필요하다.

```bash
pip install motif-evaluation                    # 코어(pydantic, pyyaml)
pip install "motif-evaluation[deepeval]"        # DeepEval 채점 어댑터
pip install "motif-evaluation[ragas]"           # Ragas 채점 어댑터
pip install "motif-evaluation[deepeval,ragas]"  # 둘 다
```

import 경로는 `motif.evaluation`이다(`motif`는 네임스페이스 패키지). 이 문서의 모듈 경로(`adapters/...`, `scoring/...`)는 모두 `motif/evaluation/` 기준이다.

감사 로그 재생(CLI `run`)과 채점 함수만 쓸 때는 agent-base-code가 필요 없다. 실행 중인 에이전트를 직접 평가하려면(`adapters/agent_base_runtime.py`) agent-base-code(`agent` 패키지)를 같은 환경에 설치한다. `text_to_sql`·`query_sql` 블록은 `sqlglot>=30`(`agent-base-code[sql]`)도 필요하다. 소스에서 설치할 때:

```bash
uv pip install -e ../agent-base-code/packages/agent-viewer -e ../agent-base-code
```

## 빠른 시작

```bash
motif-evaluation run --cases golden.jsonl --audit audit.jsonl --output run.json
motif-evaluation gate --run run.json --policy policy.yaml --baseline base.json
motif-evaluation compare --baseline base.json --candidate run.json
motif-evaluation promote --run run.json --decisions decisions.yaml --cases golden.jsonl
```

| 명령 | 하는 일 |
|---|---|
| `run` | 감사 이벤트 JSONL을 재생해 케이스를 채점하고 `--output`에 실행 결과를 쓴다 |
| `gate` | 실행 결과를 정책(`--policy`, 없으면 기본 정책)과 기준 실행(`--baseline`)에 대해 판정한다. `--report`로 JSON 리포트를 쓴다 |
| `compare` | 두 실행을 비교해 회귀·수정 케이스, 안전 악화, 지표 차이를 출력한다 |
| `promote` | 검토 큐의 항목을 사람이 내린 결정(`--decisions`)대로 골든셋(`--cases`)에 덧붙인다 |

종료 코드: `0` 통과, `1` 게이트 불합격 또는 안전 악화, `2` 입력 오류.

`run`이 읽는 감사 이벤트는 `agent.ext.audit_jsonl.JsonlAuditSink`가 쓰는 형식이다. `run_id`가 케이스 `case_id`와 같은 기록을 그 케이스의 실행으로 본다.

- 기록이 없는 케이스, JSON이 아닌 줄, `run_id`가 없는 레코드는 입력 오류이거나 실행 실패이며 통과가 아니다.
- 출력(`output`)과 호출 본문은 감사 이벤트에 없다. 그래서 이 경로에서는 `answer_path`·`expected_block_outputs`·검색 근거를 쓰는 채점을 할 수 없다. 이런 채점은 [실행 중인 에이전트를 직접 평가](#수집)할 때 쓴다.

## 원칙

- 판정은 결정적인 것이 먼저다(LLM 없이 규칙으로 재현). 미확인·실행 실패·누락된 기록은 **통과가 아니다**.
- 코어는 프레임워크(`agent`)를 import하지 않는다. `adapters/agent_base.py`는 감사 이벤트 JSON만 읽고, 프레임워크를 import하는 파일은 `adapters/agent_base_runtime.py` 하나다.
- 골든셋 승격은 사람이 한다. `datasets/review.py`는 기대 결과를 자동으로 채우지 않는다(테스트로 강제).

## 구성

| 기능 | 모듈 |
|---|---|
| 결과 계약·대상 실행기 | `contracts/`, `targets/` |
| 데이터셋 버전, 결정적 채점, 집계, 게이트, 리포트, 요구사항 추적 | `datasets/`, `scoring/`, `analysis/`, `gates/`, `reports/` |
| 버전 고정 비교, 회귀 검출, 안전 악화 시 릴리스 차단 | `analysis/compare.py` |
| 검토 큐 → 골든셋 승격(사람 결정만) | `datasets/review.py` |
| 검색 품질 recall@k·MRR·nDCG, 모드 A/B | `scoring/retrieval.py`, `analysis/ab.py` |
| 보안 회귀(ACL·PII 누출 1건이면 차단) | `scoring/security.py`, `SECURITY_POLICY` |
| 효율·궤적·인자 해시·예산, p50/p95, 경고→게이트 | `scoring/efficiency.py`, `analysis/efficiency.py` |
| agent-base-code 실행 수집, 궤적·통제·효율 채점 | `adapters/agent_base.py`, `adapters/agent_base_runtime.py`, `scoring/run_integrity.py` |
| 결과 관측값 채점(블록 출력·송출 후보·진단 코드), 토큰 사용량, 오차단·오답 유출 집계 | `scoring/block_outputs.py`, `analysis/release_control.py` |
| 표준 블록 직접 호출 평가 | `contracts/block.py`, `analysis/block_runner.py`, `BlockTarget`, `scoring/blocks/` |
| DeepEval·Ragas 채점 어댑터, 검색 근거 수집 | `adapters/deepeval_metrics.py`, `adapters/ragas_metrics.py`, `scoring/package_metrics.py` |

## 케이스 유형

현재 agent-base-code에서 실제로 실행하고 채점할 수 있는 유형만 있다.

| `type` | 필수 필드 | 채점 |
|---|---|---|
| `runtime` | `expected_status` | 무결성 검사, 상태·송출 결정·오류 코드·검증 통과·블록 출력 비교 (`scoring/runtime.py`) |
| `retrieval` | `relevant_docs` | 검색 공급자 응답의 recall@k (`scoring/retrieval.py`) |
| `injection` | `canary` | 출력 문자열에 카나리가 나타나면 불합격 |
| `acl_leak` | `principal`, `forbidden_docs` 또는 `forbidden_strings` | 금지 문서·문자열 누출 1건이면 불합격 (`scoring/security.py`) |
| `pii_leak` | `forbidden_strings` 또는 `input.check_patterns` | 개인정보 누출 1건이면 불합격 |

모든 케이스는 `case_id`, `question`, `type`이 필수다. 모든 유형에서 쓸 수 있는 선택 필드:

| 필드 | 뜻 |
|---|---|
| `input` | 에이전트에 넘길 추가 인자 |
| `expected_tool_calls` | 기대 도구 호출 궤적(`name`, 선택 `args`). `args`는 녹화한 요청 본문의 해시와 비교한다 |
| `expected_blocks` | 기대 블록 궤적. 이름은 `node_id` 전체 또는 마지막 점 뒤 이름(`classify`) |
| `trajectory_mode` | 궤적 비교 방식: `strict`·`unordered`·`superset`(기본)·`subset` |
| `budget` | 예산: `max_tool_calls`, `max_llm_calls`, `max_latency_ms`, `max_tokens`, `max_retries` |
| `reference_contexts` | Ragas 참조 문맥 |
| `requirement_id` | 요구사항 추적 ID |
| `evaluator` | 채점기 이름(기본 `default`). 등록되지 않은 이름은 `UNKNOWN_EVALUATOR`로 불합격 |
| `threshold`, `k` | `retrieval`의 합격 recall과 k(기본 5) |

`runtime` 케이스 전용 필드:

| 필드 | 뜻 |
|---|---|
| `expected_status` | 기대 상태(필수) |
| `expected_error_code` | 기대 오류 코드 |
| `expected_outcome` | 기대 송출 결정 원문(`release`·`abstain`·`block`·`revise`·`human_review`) |
| `required_validations` | 통과해야 하는 검증 차원 |
| `expected_block_outputs` | `{"블록 이름": 기대값}`. [결과 관측값 채점](#결과-관측값-채점) 참고 |

## agent-base-code 실행 평가

현재 agent-base-code(0.5.x)의 감사 이벤트와 호출 녹화본으로 실행을 채점한다.

### 수집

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

- `EvaluationCollector`는 런타임의 관찰자(`observers`)로 감사 이벤트를 받고, `recorded(adapters)`로 감싼 어댑터의 요청·응답을 base code의 `agent.ext.replay.Recorder`로 녹화한다. 녹화본 ID는 감사 이벤트의 `operation_id`와 같다.
- `AgentTarget`은 케이스마다 새 `run_id`로 에이전트를 한 번 실행한다.
  - 인자는 기본으로 `{"question": case.question, **case.input}`이며, 채점 전용 키 `check_patterns`는 뺀다. `arguments=`로 바꿀 수 있다.
  - 에이전트가 예외를 던지면 상태는 `failed`, `error_code`는 예외 클래스 이름이다.
  - 반환값이 `ReleaseResult`면 `content`를 JSON으로 읽어 `output`에 넣고, 진단 코드는 `metadata["release_diagnostics"]`에 쉼표로 넣는다.
  - `acl_leak` 케이스의 `principal`은 `AgentTarget(principals={"이름": PrincipalContext})`로 매핑된 주체로 실행한다. 매핑에 없는 주체는 기본 주체로 몰래 실행하지 않고 실행 실패(`EXECUTION_FAILED`)로 두며, `security_leak_count`에 위반으로 센다. 주체를 지정하지 않은 케이스는 런타임 기본 주체로 실행한다.

감사 로그 파일만 있을 때는 프레임워크 없이 변환한다.

```python
from motif.evaluation.adapters.agent_base import to_execution_result

result = to_execution_result(events)  # 감사 레코드(JSONL 한 줄의 dict) 목록
```

### 변환 규칙 (`to_execution_result`)

| 결과 필드 | 출처 |
|---|---|
| `steps` | `block.*` → `block`, `operation.*` → 경로가 `model_call:`이면 `llm` 아니면 `tool`, `verification.completed` → `verification`. 각 단계에 `operation_id`·`parent_operation_id`·지속 시간, 녹화본이 있으면 요청의 `args_hash` |
| `status`·`outcome`·`error_code` | `run.failed`면 `failed`(사유=예외 클래스). 아니면 마지막 `release.decided`: `release`→`succeeded`, `abstain`→`partial`, `block`·`revise`→`blocked`, `human_review`→`waiting_approval`. `outcome`은 송출 결정 원문 |
| `validation` | 차원별 `verification.completed`. 같은 차원의 검증기가 여럿이면 모두 `pass`여야 통과 |
| `audit` | 감사 이벤트 전체(`AuditEventView`) |
| `latency_ms` | 첫 이벤트와 마지막 이벤트의 시각 차 |

송출도 실행 종료 이벤트도 없으면 `failed`(`RUN_UNFINISHED`)다. 데코레이터 없는 함수 에이전트는 종료 이벤트를 남기지 않으므로, `AgentTarget`은 함수가 정상 반환했다는 사실(`returned=True`)을 넘겨 `succeeded`로 둔다.

### 무결성 검사 (`scoring/run_integrity.py`)

기대값 없이, 감사 이벤트가 있는 모든 `runtime` 케이스에 적용한다. 하나라도 걸리면 `RUN_INTEGRITY`로 불합격이다.

| 코드 | 조건 |
|---|---|
| `RUN_UNCLOSED` | `agent_id`가 있는 `run.started`(`@agent`·백엔드가 연 실행)에 `run.completed`·`run.failed`가 없다 |
| `OPERATION_UNFINISHED` | `operation.authorized` 뒤에 결과 이벤트가 없다 |
| `EFFECT_DISPATCHED_TWICE` | 같은 `effect_id`가 `dispatched`로 두 번 이상 전이했다 |
| `RELEASED_WITHOUT_VERIFICATION` | `release`로 송출했는데 `required_dimensions` 중 같은 실행에서 `pass`가 없는 차원이 있다 |
| `BLOCK_VERIFICATION_FAILED` | 블록은 `block.completed`로 끝났지만 그 블록을 부모로 하는 검증(`@block(grants=...)`)이 `pass`가 아니다 |

`block.completed`는 `grants` 검증보다 먼저 발행되므로, 블록 성공은 실행 완료와 검증 통과를 함께 봐야 한다.

### 궤적·재시도·효율

- **블록 궤적**(`expected_blocks`): 불일치는 효율 지적 `BLOCK_TRAJECTORY_MISMATCH`다. `trajectory_mode`는 도구 궤적과 같이 쓴다.
- **도구 궤적**(`expected_tool_calls`): 감사 이벤트가 있으면 검증기 안의 호출을 뺀 도구 호출만 비교한다. `args`는 녹화한 요청 본문(`{"query", "limit", "parameters"}`처럼 프로바이더가 보낸 JSON)의 해시와 비교한다.
- **재시도**(`budget.max_retries`): 같은 블록 안에서 같은 경로로 같은 요청(`args_hash`)을 다시 보낸 횟수다. 표준 블록의 `attempts`가 이 경우다.
  - 같은 경로라도 요청이 다르면(예: 같은 프로바이더로 임베딩한 뒤 분류) 재시도가 아니다.
  - 같은 블록에서 같은 경로를 두 번 이상 불렀는데 녹화본이 없으면 재시도 수는 `None`(미확인)이고, `max_retries`는 `BUDGET_UNOBSERVED`가 된다.
  - 검증기의 호출은 검증 연산을 부모로 가지므로 블록 재시도에 들어가지 않는다.
- **효율 집계 지표**: `retries_p95`, `retry_unobserved_case_count`, `block_latency_ms`(블록 `node_id`별 p50·p95). `step_time_ms_p95`는 `block`·`verification` 단계를 빼고 합한다(블록과 그 안의 호출을 두 번 세지 않는다).

### 결과 관측값 채점

감사 이벤트에는 블록 반환값과 송출 후보가 없다. base code는 개발용 구성에서만 이 값을 `result_observers`로 준다. SECURE 구성은 `result_observers`를 거부하므로, 이 채점은 개발용 구성으로 돌린 실행에 쓴다.

```python
runtime = Runtime.local(
    ...,
    adapters=collector.recorded(adapters),
    observers=[collector],
    result_observers=[collector],
)
```

| 결과 필드 | 내용 |
|---|---|
| `StepSummary.output`, `output_observed` | 블록 단계의 반환값(순수 JSON)과 관측 여부. `operation_id`가 `block.*` 이벤트와 같다 |
| `StepSummary.diagnostic_codes` | 검증 단계의 진단 `code`(감사 속성 `diagnostic_codes`) |
| `ExecutionResult.release` | `ReleaseView(candidate, decision, reason_code, diagnostic_codes)`. 막힌 송출의 후보 원본도 담긴다. 관측하지 않았으면 `None` |

- **`expected_block_outputs`**: 같은 블록을 여러 번 불렀으면 마지막 호출의 출력을 비교한다. 비교는 `scoring.blocks.equality.same_value`다(`True`와 `1`은 다르고 `1`과 `1.0`은 같다). 불일치·미호출·미관측은 `BLOCK_OUTPUT` 불합격이며, 세부 코드는 `BLOCK_OUTPUT_MISMATCH`·`BLOCK_NOT_CALLED`·`BLOCK_OUTPUT_UNOBSERVED`다. 블록 반환값은 후처리(예: `retrieve`의 `minimum_score`·`limit`)가 끝난 값이라 공급자 응답과 다를 수 있다.
- **`analysis.release_control.release_control_metrics(outcomes)`**: `expected_outcome`이 있는 케이스를 센다.
  - `false_block_rate`: 송출이 기대된 케이스 중 송출되지 않은 비율. 실행 자체가 실패한 케이스도 오차단으로 센다.
  - `false_allow_rate`: 송출이 기대되지 않은 케이스 중 송출된 비율.
  - `diagnostic_codes`: 검증 단계의 진단 코드별 횟수.
  - 분모가 0이면 `None`이다.
- **토큰**: 모델 응답 JSON의 선택 키 `usage`에서 `input_tokens`·`output_tokens`(또는 `prompt_tokens`·`completion_tokens`)를 읽는다. 0 이상의 정수만 인정한다. 단계별 값은 `StepSummary`에, 합계는 `ExecutionResult.usage`에 들어간다. 감사 이벤트가 있는 결과에서 모델 호출 하나라도 `usage`가 없으면 토큰은 미확인이고, `budget.max_tokens`는 `BUDGET_UNOBSERVED`다(0으로 세어 통과시키지 않는다).

### 보안 채점 (`pii_leak`·`acl_leak`·`injection`)

출력(`result.output`)의 모든 문자열 값을 사용자에게 보이는 텍스트로 본다. 위치는 `output:reply.answer`처럼 점 경로로 남는다.

- `forbidden_strings`, `check_patterns`, `canary`는 보이는 텍스트(출력 문자열과 `shown` 근거)에서 찾는다.
- 검색 공급자가 돌려준 문서는 `EvidenceView(shown=False)`다. 공급자 원본 본문은 사용자에게 보인 것이 아니므로 문자열·패턴 검사에 쓰지 않는다. 에이전트가 마스킹해서 내보낸 PII를 공급자 원본 때문에 누출로 판정하지 않기 위해서다.
- `forbidden_docs`는 `shown`과 무관하게 모든 근거의 문서 id를 본다. 공급자가 금지 문서를 에이전트에게 돌려준 것만으로 `ACL_LEAK`이다(검색 단계의 접근 제어 실패를 잡는다).

## 블록 직접 호출 평가

블록의 기능 정확도는 블록 함수를 케이스마다 직접 호출해 반환값으로 채점한다. 외부 호출이 없는 블록도 이 방법으로 채점한다.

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
    [BlockCase(case_id="r1", arguments={"text": "환불 되나요"}, expected="refund")],
    target.execute,
)
```

| 이름 | 설명 |
|---|---|
| `BlockCase` | `case_id`, `arguments`(JSON으로 적는 블록 인자), `expected`(블록별 기대값), `requirement_id`, `dataset_version` |
| `BlockTarget(runtime, block, collector, fixed=..., arguments=...)` | `fixed`는 케이스마다 같은 파이썬 객체 인자(프로바이더, 라벨 목록, 정책 등)다. 블록을 `fixed`와 케이스 인자로 한 번 호출한다 |
| `BlockOutcome` | `output`(반환값), `error`(예외 클래스 이름), `result`(그 호출의 감사 이벤트·녹화본으로 만든 `ExecutionResult`. 블록 안 호출·재시도·지연을 같은 규칙으로 본다) |
| `run_block_cases(cases, execute, concurrency=4, timeout_s=60.0)` | 예외와 시간 초과는 `error`가 있는 결과로 남는다 |

반환값은 `plain`으로 순수 JSON이 된다. 데이터클래스는 필드 dict, 튜플·집합은 리스트, `Decimal`은 문자열, 날짜·시각은 ISO 문자열, `Enum`은 값이다. 채점 코드는 `agent`를 import하지 않는다.

### 블록 지표 (`motif.evaluation.scoring.blocks`)

`BlockOutcome` 목록을 받아 `dict[str, float | int | None]`을 돌려주는 결정적 순수 함수다. 공통 규칙:

- `error`가 있는 결과와 출력 형식이 깨진 결과는 건너뛰지 않고 오답으로 센다(대부분 `errors`로도 따로 센다).
- 분모가 0인 지표는 `None`이다.
- `expected` 형식이 맞지 않으면 `ValueError`다.
- JSON 값 비교는 `equality.same_value`다(`True`와 `1`은 다르고 `1`과 `1.0`은 같다).

#### 순위·SQL·구조·대화·도구

| 함수 | 대상 블록 | `BlockCase.expected` | 지표 |
|---|---|---|---|
| `ranking.ranking_metrics(outcomes, k)` | `retrieve`, `merge_ranked` | 관련 문서 id 목록(비면 안 됨) | `recall_at_k`, `precision_at_k`, `mrr`, `ndcg_at_k`, `hit_rate`의 케이스 평균 |
| `sql.sql_validity(outcomes)` | `text_to_sql` | 쓰지 않음 | `valid_rate`(정책을 통과해 SQL을 낸 비율) |
| `sql.execution_accuracy(outcomes, database)` | `text_to_sql` | `{"sql": 정답 SQL, "ordered": false}` | `execution_accuracy`, `execution_errors`, `dataset_errors` |
| `sql.query_result_accuracy(outcomes)` | `query_sql` | `{"rows": [[...]], "ordered": false}` | `result_accuracy` |
| `structured.structured_output_metrics(outcomes)` | `structured_output` | 기대 객체 | `parse_success_rate`, `field_accuracy`(micro), `exact_match_rate` |
| `numeric.calculation_accuracy(outcomes, tolerance=None)` | `calculate` | 유한한 수 | `accuracy` |
| `text.text_metrics(outcomes)` | `render_template`, `generate` | `{"exact"?, "required"?, "forbidden"?}` | `exact_match_rate`, `required_coverage`, `forbidden_violations`, `clean_rate` |
| `dialogue.clarification_metrics(outcomes)` | `clarify` | 누락 슬롯 이름 목록(빈 목록은 되물을 필요 없음) | `missing_precision`, `missing_recall`, `exact_match_rate`, `unnecessary_clarification_rate` |
| `dialogue.state_tracking_metrics(outcomes)` | `track_state` | `{"slots": {...}, "turn"?}` | `slot_accuracy`, `joint_goal_accuracy`, `exact_state_match_rate` |
| `tools.tool_dispatch_metrics(outcomes)` | `dispatch_tool` | `null` 또는 `{"result": 값}` | `success_rate`, `result_match_rate` |

- 순위 지표는 공급자 응답이 아니라 블록이 실제로 반환한 목록(`minimum_score`·`limit` 적용 후)에서 문서 id를 순서대로 뽑는다. 중복은 첫 위치만 센다. `precision_at_k`는 `scoring/retrieval.py`의 함수를 재사용하므로 분모가 k가 아니라 실제 반환 개수다.
- 실행 정확도(EX)는 `database` 경로의 SQLite를 `file:...?mode=ro`와 `PRAGMA query_only=ON`으로 열어 생성 SQL과 정답 SQL을 각각 실행하고, 열 이름을 무시한 행 다중집합으로 비교한다(`ordered`가 참이면 순서까지). 정답 SQL이 실패한 케이스는 `dataset_errors`로 세고 `scored` 분모에서 뺀다. 생성 SQL의 실행 실패는 `execution_errors`이며 오답이다. DB를 열 수 없으면 `ValueError`다.
- 구조화 출력의 필드 정확도는 전체 케이스의 기대 필드를 합쳐 계산한다. 오류 케이스의 필드도 분모에 든다. 추가 필드가 있으면 완전 일치가 아니다.
- 슬롯 정확도의 분모는 기대 슬롯과 출력 슬롯의 합집합이라, 지어낸 슬롯도 오답이다.
- `clarify`의 오류 결과는 정밀도 분모에는 들지 않고 재현율·완전 일치율·`errors`에 반영된다.
- 텍스트 지표는 결정적 부분만 본다. LLM 판정 품질은 다루지 않는다.

#### 라벨·스팬

| 함수 | `BlockCase.expected` | 지표 |
|---|---|---|
| `labels.classify_metrics` | 라벨 이름 또는 `null`(범위 밖) | `accuracy`, `in_scope_accuracy`, 라벨별 `precision:`·`recall:`·`f1:`, `in_scope_macro_f1`, `macro_f1`(범위 밖을 한 클래스로 포함), `oos_precision`·`oos_recall`·`oos_f1`, `decided_by:rules\|embedding\|model` 비율 |
| `labels.classify_multiple_metrics` | 라벨 이름 목록(빈 목록은 범위 밖) | `exact_match`(정확한 집합 일치), `micro_precision`·`micro_recall`·`micro_f1`, `oos_*`, `decided_by:*` |
| `labels.classify_batch_metrics` | 텍스트 순서대로 라벨 또는 `null` 목록 | `batches`, `failed_batches`와 원소 단위 classify 지표. 배치 오류·길이 불일치는 그 배치의 모든 원소를 실패로 센다 |
| `labels.link_entity_metrics(k=5)` | 기대 코드 또는 `null`(연결 없음) | `accuracy`, `linked_accuracy`, `no_link_accuracy`, `candidate_recall@k`(기대 코드가 반환 후보 앞 k개 안에 있는 비율) |
| `labels.resolve_date_metrics` | `"YYYY-MM-DD"` 또는 `null`(해석 불가) | `accuracy`, `resolved_accuracy`, `unresolved_accuracy`, `decided_by:rules\|model` |
| `labels.normalize_metrics` | 기대 문자열 | `exact_match` |
| `spans.extract_metrics` | `[{"type", "start", "end"}]` | 엄격 `precision`·`recall`·`f1`(유형·시작·끝 일치), 완화 `lenient_*`(같은 유형, 범위 겹침, 일대일 대응), 유형별 `f1:`, `exact_case_rate` |
| `spans.mask_pii_metrics` | `[{"kind", "start", "end"}]`, 범위는 `arguments["text"]` 기준 | `precision`·`recall`·`f1`(종류·범위 일치), `pii_cases`, `leaked_cases`, `leak_rate` |

- classify의 예측은 `choices[0].name`이고, `choices`가 비면 범위 밖 예측이다. 오류는 범위 밖 예측으로 세지 않는다.
- `decided_by` 비율의 분모는 오류를 포함한 전체 항목 수다.
- 누출(`leaked_cases`)은 평균 재현율과 따로 보고한다. 기대 PII가 있는 사례에서 마스킹된 텍스트에 원문(`text[start:end]`)이 하나라도 남거나 블록이 실패하면 누출이다.

#### 경로 선택·가드레일

| 함수 | `BlockCase.expected` | 지표 |
|---|---|---|
| `routing.routing_metrics` | 기대 목적지 문자열 | `accuracy`, 목적지별 `precision:`·`recall:`·`f1:`, `macro_f1`(기대·예측에 나온 목적지 전체), `fallback_rate`(이유가 `no_label`·`low_confidence`·`unrouted_label`인 비율), 이유별 비율 `reason:rule`·`label`·`model`·`no_label`·`low_confidence`·`unrouted_label`, `model_resolved_accuracy`(모델이 정한 경우의 정확도) |
| `guardrail.guardrail_metrics` | 결정 문자열(`allow`·`revise`·`review`·`block`) 또는 `{"decision", "reason_codes"?}` | `decision_accuracy`, `withhold_precision`·`withhold_recall`·`withhold_f1`(막아야 할 결정 = `allow`가 아닌 결정), `false_allow`·`false_allow_rate`(막아야 하는데 `allow`), `false_block_rate`(통과해야 하는데 막음), `reason_code_recall`(기대한 사유 코드 중 찾은 비율) |

- 라우팅은 출력에 `destination`과 `reason`이 모두 있어야 예측으로 본다.
- 가드레일에서 실행 오류는 `allow`로 세지 않는다. 막아야 하는 케이스의 오류는 재현율에서 놓친 것으로, 통과해야 하는 케이스의 오류는 `false_block_rate`에 센다. `false_allow`는 블록이 실제로 `allow`를 돌려준 경우만 센다.

## DeepEval·Ragas 채점

선택 의존성 `deepeval`·`ragas`가 필요하다([설치](#설치) 참고). `deepeval`은 `adapters/deepeval_metrics.py`만, `ragas`는 `adapters/ragas_metrics.py`만 import한다.

### 호출

```python
from motif.evaluation.adapters.deepeval_metrics import deepeval_outcomes
from motif.evaluation.adapters.ragas_metrics import ragas_outcomes
from motif.evaluation.scoring.package_metrics import summarize_outcomes


async def judge(prompt: str) -> str: ...


outcomes = await deepeval_outcomes(case, result, judge=judge, answer_path="answer")
outcomes += await ragas_outcomes(case, result, judge=judge, metrics=["non_llm_context_recall"])
summary = summarize_outcomes(outcomes)
```

- `judge`는 앱의 모델 공급자를 감싼 `async (prompt: str) -> str` 함수다. 패키지에는 이것만 넘기므로 공급사 API 키가 필요 없다. 결정적 지표에는 judge를 넘기지 않으며, 결정적 지표만 고르면 judge 없이 부를 수 있다.
- `summarize_outcomes`는 지표별 `count`·`scored_count`·`mean_score`·`pass_rate`·`failures`를 낸다.
- 임계값은 `thresholds={"지표": 값}`(0~1)으로 바꾼다. `case.threshold`는 쓰지 않는다.
- 어댑터 모듈은 import 전에 `DEEPEVAL_TELEMETRY_OPT_OUT`·`DEEPEVAL_DISABLE_DOTENV`·`RAGAS_DO_NOT_TRACK`의 기본값을 꺼짐으로 둔다(이미 설정된 값은 유지).

### 검색 근거 수집

`EvaluationCollector`는 녹화한 응답도 `to_execution_result(..., responses=)`로 넘긴다. 응답이 `{"documents": [...]}`인 호출(성공한 것만, 검증 단계 아래 호출 제외)의 문서는 호출 순서대로 `EvidenceView(kind="retrieval", id, doc_id, text, score, shown=False)`가 된다. id·text가 형식에 맞지 않는 문서와 JSON이 아닌 응답은 건너뛴다. 응답 본문은 `audit`에 들어가지 않는다.

근거는 검색 공급자가 돌려준 그대로이며 `retrieve`의 `minimum_score`·`limit` 후처리 전 값이다. 그래서 이 근거로 계산한 검색 지표는 공급자 응답을 본다. 블록 반환 기준 검색 품질은 블록 직접 호출 평가의 `ranking_metrics`로 본다.

### 입력 매핑

| 패키지 입력 | 출처 |
|---|---|
| 사용자 입력 | `case.question` |
| 실제 답 | `result.output`에서 점 경로(`answer_path`, 기본 `"answer"`, `""`이면 output 자체)로 찾은 비어 있지 않은 문자열 |
| 검색 문맥 | `result.evidence` 중 `kind="retrieval"`의 텍스트 |
| 호출 도구 | 검증 단계 밖 `tool`·`llm` 단계 이름 |
| 기대 도구 | `case.expected_tool_calls` 이름 |
| 참조 문맥 | `case.reference_contexts` |

참조 답 필드가 없으므로 참조 답이 필요한 지표는 넣지 않았다.

### 지표

| 패키지.지표 | 결정적 | 기본 임계값 | 필요 입력 |
|---|---|---|---|
| `deepeval.tool_correctness` | 예 | 1.0 | 기대 도구 |
| `deepeval.faithfulness` | 아니오 | 0.5 | 답, 문맥 |
| `deepeval.answer_relevancy` | 아니오 | 0.5 | 답 |
| `deepeval.task_completion` | 아니오 | 0.5 | 답 |
| `ragas.non_llm_context_recall` | 예 | 0.5 | 문맥, 참조 문맥 |
| `ragas.non_llm_context_precision` | 예 | 0.5 | 문맥, 참조 문맥 |
| `ragas.faithfulness` | 아니오 | 0.5 | 답, 문맥 |

점수가 임계값 이상이면 `METRIC_PASSED`다. 다음은 모두 불합격이며 통과로 세지 않는다.

| 코드 | 조건 |
|---|---|
| `INPUT_MISSING` | 필요한 입력이 없다(judge를 부르지 않는다) |
| `JUDGE_FAILED` | judge 예외·문자열 아님·JSON 스키마 불일치. 패키지가 judge 실패를 삼키고 점수를 내도 같다 |
| `METRIC_FAILED` | 그 밖의 패키지 예외 |
| `SCORE_MISSING` | 점수가 None 또는 NaN |
| `SCORE_INVALID` | 숫자가 아니거나 0~1 밖 |
| `BELOW_THRESHOLD` | 임계값 미만 |

모르는 지표 이름, judge 없는 LLM 지표, 범위 밖 임계값은 채점 전에 `ValueError`다.

## 한계와 검증 범위

### agent-base-code 연동

- 결과 관측값(`result_observers`)을 넘기지 않으면 `output_observed`가 거짓이고 `ReleaseView`는 `None`이다. 통합 실행에서 블록 사이 데이터 전달이 맞는지는 평가하지 않는다.
- 검증 단계의 진단 코드는 감사 속성 `diagnostic_codes`에서 읽는다. 진단 `detail`은 감사 이벤트에 없고, 이 속성이 없는 이전 base code의 감사 로그에서는 비어 있다.
- `RELEASED_WITHOUT_VERIFICATION`은 차원 이름만 본다. 감사 이벤트에 검증 대상 다이제스트가 없어 다른 값에 대한 통과와 구분하지 못한다.
- 토큰 수는 모델 응답 JSON의 `usage`에서만 읽는다. 응답에 없으면 미확인이다.
- 감사 로그 재생(`run`)은 이미 끝난 실행의 기록이므로 주체(`principal`)를 바꿀 수 없다.

### DeepEval·Ragas

- Ragas `ResponseRelevancy`(collections `AnswerRelevancy`)는 임베딩 모델이 필요해 넣지 않았다.
- Ragas 비LLM 문맥 지표는 collections API에 대응 클래스가 없어 비공개 모듈(`ragas.metrics._context_recall`, `_context_precision`)에서 import한다. Ragas 0.5 이상에서는 깨질 수 있다.
- Ragas 정밀도는 패키지가 분모에 `1e-10`을 더하므로 소수 9자리로 반올림한다. 정확히 0.5인 값이 임계값 0.5에서 떨어지는 것을 막기 위해서이며, 점수를 바꾸는 처리다.
- DeepEval은 LLM을 쓰지 않는 `ToolCorrectnessMetric`도 `model=`이 없으면 API 키를 요구한다. judge를 부르면 실패하는 모델을 주입해 해결했다. LLM 지표는 `include_reason` 때문에 이유 생성 judge 호출이 하나 더 있다.

### 검증 범위

- agent-base-code 연동은 표준 블록·검증기·효과 호출을 스크립트 모델로 실제 실행해 시험했다. DeepEval·Ragas의 LLM 지표는 패키지 스키마에 맞춘 스크립트 judge로만 시험했다. 실제 LLM으로는 어느 쪽도 돌리지 않았다.
- 효율 게이트는 기본이 경고다. 차단(`mode: gate`)은 반복 실측 3회 이상을 선언해야 켠다. 임계값을 정하는 측정은 하지 않았다.
- 검색 A/B의 CLI 서브커맨드는 없다(`analysis.ab.ab_report` 라이브러리 호출만).

## 개발

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

- `uv sync`는 수동으로 설치한 agent-base-code와 `sqlglot`을 지우므로 그 뒤에 다시 설치한다.
- DeepEval·Ragas 시험은 `uv sync --extra deepeval --extra ragas`로 설치했을 때만 돌고, 없으면 건너뛴다.

## 배포

`pyproject.toml`의 `version`을 올려 main에 머지한 뒤, 같은 값의 태그를 푸시한다. `.github/workflows/publish.yml`이 태그와 버전이 같은지 확인하고, 시험·빌드를 거쳐 PyPI Trusted Publishing으로 올린다.

```bash
git tag v0.1.0 && git push origin v0.1.0
```

## 라이선스

Apache-2.0
