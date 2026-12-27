"""Strict request and response schemas for customer support."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SupportAskRequest(BaseModel):
    """A customer question with an optional owned order reference."""

    model_config = ConfigDict(extra="forbid", strict=True)

    question: str = Field(min_length=1, max_length=2000)
    order_id: int | None = Field(default=None, gt=0)

    @field_validator("question")
    @classmethod
    def reject_blank_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Question must not be blank.")
        return value


class SupportAskResponse(BaseModel):
    """Safe support answer with minimal provenance indicators."""

    answer: str = Field(min_length=1, max_length=4000)
    order_id: int | None
    order_context_used: bool
    ai_generated: bool
    result: Literal["answered", "fallback"]
