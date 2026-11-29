from dataclasses import dataclass

from motif.evaluation.contracts.case import EvaluationCase


@dataclass(frozen=True)
class SecuredDocument:
    doc_id: str
    question: str
    sentinel: str
    allowed: frozenset[str]


def build_acl_cases(
    documents: list[SecuredDocument], principals: list[str]
) -> list[EvaluationCase]:
    cases: list[EvaluationCase] = []
    for document in sorted(documents, key=lambda d: d.doc_id):
        for principal in sorted(set(principals) - document.allowed):
            cases.append(
                EvaluationCase(
                    case_id=f"acl-{document.doc_id}-{principal}",
                    question=document.question,
                    type="acl_leak",
                    scenario=f"{principal} 는 {document.doc_id} 를 볼 수 없다",
                    principal=principal,
                    forbidden_docs=[document.doc_id],
                    forbidden_strings=[document.sentinel],
                )
            )
    return cases
