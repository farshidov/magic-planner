"""Small TypeSafe judgments used by personal task automation."""

from __future__ import annotations

from semantic_judgments.client import evaluate_state

from .policy import FIELD_RISK

MAX_QUESTIONS_PER_CALL = 24


def _question_set(candidate: dict, contexts: list[dict]):
    from typesafe_sdk import Choice, Noul

    changes = candidate.get("changes") or {}
    options = {str(row["id"]): f'{row["label"]}: {row.get("definition", "")}' for row in contexts}
    options["none"] = "None of the listed contexts is a good fit, or the list is incomplete."
    questions = {
        "primary_context": Choice(
            instructions=(
                "Select the one context that best matches the responsibility and intended outcome of `current_item`. "
                "Use the supplied definitions, examples and boundaries. A shared verb or similar title alone is not enough. "
                "Choose `none` if no option fits or the candidate set is incomplete."
            ),
            criteria=options,
        ),
        "any_context_fits": Noul(
            instructions=(
                "Does at least one supplied context genuinely fit the responsibility or outcome of `current_item`? "
                "Do not infer a fit from title-word similarity alone."
            ),
            criteria={"true": "At least one listed context fits based on its definition and evidence.", "false": "No listed context is established as a fit."},
        ),
    }
    for context in (contexts if "related_context_ids" in changes else []):
        key = f"related_context_{context['id']}_fits"
        questions[key] = Noul(
            instructions=(
                f"Does context `{context['id']}` have an independently meaningful relationship to `current_item`, "
                "beyond merely sharing a word or verb? The context's definition and examples are included in state."
            ),
            criteria={"true": "This context is independently relevant to the work.", "false": "It is not independently relevant or evidence is insufficient."},
        )
    for field, proposal in changes.items():
        if field not in FIELD_RISK:
            continue
        questions[f"field_{field}_supported"] = Noul(
            instructions=(
                f"Does the evidence in `evidence_by_field.{field}` support applying the proposed value "
                f"`candidate.changes.{field}` to `current_item`? A guess or missing evidence means no. "
                "For status done, require evidence the specific task was actually completed; a due date passing is not evidence."
            ),
            criteria={
                "true": "The supplied source explicitly states or strongly establishes this exact value for this item.",
                "false": "The evidence is missing, ambiguous, contradicted, is merely a plan, or does not identify this item.",
            },
        )
        questions[f"field_{field}_conflicts"] = Noul(
            instructions=(
                f"Does `evidence_by_field.{field}` conflict with the proposed value `candidate.changes.{field}` "
                "or with an explicit confirmed value in the supplied state?"
            ),
            criteria={"true": "There is explicit contradictory evidence.", "false": "No contradiction is shown in the supplied evidence."},
        )
    return questions


def _serialize(response) -> dict:
    result = {}
    for key, answer in response.answers.items():
        row = {"type": answer.type}
        if answer.type == "noul":
            row["probability"] = float(answer.noul)
        elif answer.type == "choice":
            row.update(
                choice=str(answer.choice), confidence=float(answer.confidence),
                probabilities={str(key): float(value) for key, value in answer.probabilities.items()},
            )
        elif answer.type == "score":
            row.update(
                score=float(answer.score), confidence=float(answer.confidence),
                probabilities={str(key): float(value) for key, value in answer.probabilities.items()},
            )
        result[key] = row
    return result


def judge_candidate(*, state: dict, candidate: dict, contexts: list[dict]) -> tuple[dict, str]:
    """Evaluate independent bounded judgments in batches of at most 24 questions."""
    questions = _question_set(candidate, contexts)
    evidence = {**state, "candidate": candidate, "evidence_by_field": candidate.get("evidence_by_field", {})}
    answers: dict = {}
    model = ""
    keys = list(questions)
    for offset in range(0, len(keys), MAX_QUESTIONS_PER_CALL):
        subset = {key: questions[key] for key in keys[offset:offset + MAX_QUESTIONS_PER_CALL]}
        response = evaluate_state(evidence, subset, long_context=False)
        answers.update(_serialize(response))
        model = str(getattr(response, "model", "") or model)
    return answers, model

