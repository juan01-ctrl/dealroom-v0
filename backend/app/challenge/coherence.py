"""Whether a reply fits the conversation, checked before it is sent.

Two levels. Code-level rules always run and cost nothing: they live where the reply is built
(``negotiation.quote_reply`` asks instead of repeating a price when a message talks about terms
nobody could read; ``voice`` never claims a flag or a deadline that does not exist). The model
judge reads the transcript and the reply and names one issue. When it finds one, the workflow
re-reads the brand's message with the judge's note as a hint and rebuilds the reply from code;
the judge never writes a reply itself, so the worst a wrong verdict can do is cost one read.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Issue = Literal[
    "none",
    "ignored_change",
    "reasked_known",
    "unanswered_question",
    "missed_acceptance",
    "false_claim",
    "wrong_language",
    "contradiction",
]
# Issues a better reading of the brand's message can fix.
READING_ISSUES = {"ignored_change", "reasked_known", "missed_acceptance", "unanswered_question"}


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    coherent: bool
    issue: Issue = "none"
    explanation: str = Field(default="", max_length=300)

    @field_validator("explanation", mode="before")
    @classmethod
    def shorten(cls, value):
        # The explanation is advisory: a long one is cut, not a reason to discard the verdict.
        return value[:300] if isinstance(value, str) else value
