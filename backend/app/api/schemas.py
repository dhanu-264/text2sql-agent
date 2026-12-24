from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class QueryRequest(BaseModel):
    question: str = Field(min_length=3, max_length=500, description="Business question in plain English")

    @field_validator("question")
    @classmethod
    def _clean(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("question is too short")
        if _CONTROL.search(v):
            raise ValueError("question contains control characters")
        return v


class HealthResponse(BaseModel):
    status: str
    postgres: bool
    redis: bool | None
    llm_provider: str
    llm_model: str | None
    embedding_model: str
    cache_enabled: bool
    cache_entries: int | None = None
