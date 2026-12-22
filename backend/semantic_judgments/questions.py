"""Small, versioned questions for the first Planner semantic shadow use case."""

from typesafe_sdk import Choice, Noul, NoulCriteria, Score

CONTEXT_VERSION = "must-win-context-v1"
POLICY_VERSION = "jev-shadow-v1"


def questions_for_initiatives(initiative_options: dict[str, str]):
    """Return typed questions; the candidate list always has an explicit no-match."""
    criteria = {key: title for key, title in initiative_options.items()}
    criteria["none"] = "No listed initiative is a good fit, or the candidate list is incomplete."
    return {
        "supports_key_result": Noul(
            instructions=(
                "Does this concrete task meaningfully support the stated key result, based only on the supplied context? "
                "This is a semantic signal, not proof of impact, authorization, or a reason to change the plan."
            ),
            criteria=NoulCriteria(
                true="The task has a plausible direct or enabling relationship to the key result.",
                false="The task is unrelated, contradicts the result, or the supplied context does not establish a meaningful relationship.",
            ),
        ),
        "actionability": Score(
            instructions="How ready is this task title to be acted on as one next step?",
            criteria=[
                "0: Too vague to identify a concrete action.",
                "1: Direction is visible, but important action details are missing.",
                "2: A clear action is present, with some scope or outcome ambiguity.",
                "3: A concrete, bounded next action is clear from the title.",
            ],
        ),
        "best_existing_initiative": Choice(
            instructions=(
                "Which listed existing initiative best fits this task? The listed candidates may be incomplete; choose none when no listed candidate is a reasonable fit."
            ),
            criteria=criteria,
        ),
    }
