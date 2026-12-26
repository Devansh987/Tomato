"""AI Support request/response schemas."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.base import DelayReason


class SupportAskRequest(BaseModel):
    order_id: UUID
    question: str = Field(min_length=2, max_length=1000)


class ToolCallTrace(BaseModel):
    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any]


class SupportAskResponse(BaseModel):
    order_id: UUID
    question: str
    answer: str
    grounded: bool = True
    is_delayed: bool = False
    delay_reason: DelayReason | None = None
    tools_called: list[ToolCallTrace] = Field(default_factory=list)
    llm_provider: str
