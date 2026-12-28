"""Strict Pydantic action and output schemas for all three AgentTrust roles.

Unknown action names or unexpected extra keys are rejected immediately at the
schema boundary before any tool or state change runs.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ScoutPlan(BaseModel):
    """Structured action emitted by the Scout (Planner) role."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["discover", "clarify", "summarize"]
    quantity: int | None = None
    deadline_days: int | None = None
    budget: int | None = None
    clarification_question: str | None = None
    explanation: str | None = None


class CalcDecision(BaseModel):
    """Structured action emitted by the Calc / Spare (Analyst) role."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["run_calculator", "submit_proposal"]
    strategy: str = Field(default="ceiling_packs_total_asc", min_length=1)
    proposed_winner: str | None = None
    proposed_total: int | None = None
    notes: str = ""


class CheckVerdict(BaseModel):
    """Structured action emitted by the Check (Auditor) role."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["run_enumeration", "submit_verdict"]
    verdict: Literal["accept", "dispute", "retry"] = "accept"
    mismatch_field: str | None = None
    expected_total: int | None = None
    reason: str = ""
