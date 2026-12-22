from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class PolicyAdvice:
    decision_key: str
    suggested_presentation: str
    preference_candidate: bool
    explanation: str
    advisory_only: bool = field(default=True, init=False)


class PolicyAdvisor(Protocol):
    def advise(self, context: dict) -> PolicyAdvice:
        ...
