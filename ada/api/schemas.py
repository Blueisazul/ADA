"""
Pydantic DTO schemas for ADA Developer Studio API (Phase 2.2).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class CreateSessionRequest(BaseModel):
    session_id: Optional[str] = Field(default=None, max_length=128)
    mode: str = Field(default="CODE", max_length=32)


class UpdateModeRequest(BaseModel):
    mode: str = Field(..., min_length=1, max_length=32)


class SubmitMessageRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=100_000)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ResolveApprovalRequest(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=128)
    approved: bool


class SessionSummaryResponse(BaseModel):
    session_id: str
    active_mode: str
    workspace_path: str = ""
    message_count: int = 0
    status: str = "ACTIVE"


class JobResponse(BaseModel):
    job_id: str
    session_id: str
    prompt: str
    status: str
    created_at: float
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
