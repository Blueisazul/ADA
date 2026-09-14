# type: ignore
"""
Phase 24: Qwen Planner for ADA 0.3.
Generates structured DAG plans and handles evidence-driven replanning using LLMClient / OllamaClient.
"""

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from ada.core.llm_client import LLMClient
from ada.core.context import ContextBuilder
from ada.planning.models import (
    PlanState,
    PlanStepState,
    PlanStep,
    StructuredPlan,
    PlanRevision,
    PlanValidationError,
)
from ada.planning.policy import ExecutionIntent


SYSTEM_PLANNING_PROMPT = """You are the Lead Planning Agent for ADA 0.3.
Your task is to decompose high-level development goals into a structured, sequential DAG plan composed of distinct PlanSteps.

CRITICAL RULES:
1. Output MUST be a valid JSON object only. No markdown prose around the JSON.
2. Step IDs must be unique strings like "step_1", "step_2", "step_3".
3. Step dependencies must reference valid preceding step IDs (no cycles, no self-dependencies).
4. allowed_tools must ONLY contain valid tools from: "read_files", "list_files", "search", "apply_patch", "run_tests", "shell", "git". Always include "read_files", "search", and "run_tests" for code inspection and verification.
5. NEVER request forbidden tool names like "cmd", "exec", "powershell".
6. verification_criteria must be a non-empty list of criteria strings describing how step completion is verified.

JSON FORMAT SCHEMA:
{
  "goal": "<string>",
  "steps": [
    {
      "id": "step_1",
      "objective": "<string>",
      "dependencies": [],
      "allowed_tools": ["list_files", "read_files", "search", "run_tests"],
      "affected_paths": ["calculator.py"],
      "verification_criteria": ["Current divide behavior analyzed"]
    },
    {
      "id": "step_2",
      "objective": "<string>",
      "dependencies": ["step_1"],
      "allowed_tools": ["read_files", "search", "run_tests"],
      "affected_paths": ["calculator.py"],
      "verification_criteria": ["Correct return value implemented"]
    }
  ]
}
"""


class QwenPlanner:
    """
    Structured planning engine powered by Qwen3 8B.
    Proposes initial StructuredPlans and revision plans upon evidence-driven invalidation.
    """

    def __init__(
        self,
        llm_client: LLMClient,
        workspace: Path,
        context_builder: Optional[ContextBuilder] = None,
    ) -> None:
        self.llm_client = llm_client
        self.workspace = Path(workspace).resolve()
        self.context_builder = context_builder or ContextBuilder(self.workspace)

    def plan(
        self,
        objective: str,
        extra_context: str = "",
        execution_intent: Optional[ExecutionIntent] = None,
    ) -> StructuredPlan:
        """
        Generates an initial StructuredPlan for the given objective under execution_intent constraints.
        """
        if not objective or not objective.strip():
            raise PlanValidationError("Objective must be a non-empty string.")

        clean_obj = objective.strip()
        extra_ctx_str = extra_context.strip() if extra_context else ""

        builder_ctx_str = ""
        if self.context_builder:
            try:
                builder_ctx_str = self.context_builder.build_context_summary(clean_obj).strip()
            except Exception:
                builder_ctx_str = ""

        if extra_ctx_str and builder_ctx_str:
            bounded_ctx = f"{extra_ctx_str}\n\n{builder_ctx_str}"
        elif extra_ctx_str:
            bounded_ctx = extra_ctx_str
        elif builder_ctx_str:
            bounded_ctx = builder_ctx_str
        else:
            bounded_ctx = ""

        gov_block = ""
        if execution_intent:
            if execution_intent.read_only or not execution_intent.mutation_allowed:
                gov_block = (
                    "\n\nGOVERNANCE RESTRICTION (MANDATORY):\n"
                    "- Execution intent is strictly READ-ONLY (ANALYSIS / PROPOSE ONLY).\n"
                    "- You MUST NOT propose steps with mutating tools ('apply_patch', 'write_file', 'create_file', 'delete_file', 'unlink').\n"
                    "- Only inspection tools ('read_files', 'list_files', 'search') are permitted."
                )
            elif execution_intent.approval_required:
                gov_block = (
                    "\n\nGOVERNANCE RESTRICTION (MANDATORY):\n"
                    "- Execution intent is MUTATION_GATED: mutations require user approval before execution."
                )

        prompt = (
            f"{SYSTEM_PLANNING_PROMPT}{gov_block}\n\n"
            f"OBJECTIVE: {clean_obj}\n\n"
            f"PROJECT CONTEXT:\n{bounded_ctx}\n\n"
            "Produce the JSON plan now:"
        )

        response_text = self.llm_client.generate(prompt)
        plan_dict = self._parse_json_response(response_text, fallback_goal=clean_obj)

        steps: List[PlanStep] = []
        for sd in plan_dict.get("steps", []):
            steps.append(PlanStep.from_dict(sd))

        if not steps:
            # Construct a safe default single step if LLM failed to produce steps
            default_tools = ["list_files", "read_files", "search"]
            if execution_intent and not execution_intent.read_only and execution_intent.mutation_allowed:
                default_tools.append("run_tests")
            steps = [
                PlanStep(
                    id="step_1",
                    objective=f"Analyze: {clean_obj}",
                    dependencies=[],
                    allowed_tools=default_tools,
                    affected_paths=[],
                    verification_criteria=["Independent verification passes"],
                )
            ]

        # Defensive enforcement: LLM can propose, but CANNOT relax ExecutionIntent restrictions
        if execution_intent and (execution_intent.read_only or not execution_intent.mutation_allowed):
            mutating_tool_names = {"apply_patch", "write_file", "create_file", "delete_file", "unlink"}
            for step in steps:
                step.allowed_tools = [t for t in step.allowed_tools if t not in mutating_tool_names]
                if not step.allowed_tools:
                    step.allowed_tools = ["read_files", "search"]

        goal = plan_dict.get("goal") or clean_obj
        plan_meta = dict(plan_dict.get("metadata", {}))
        if execution_intent:
            plan_meta["execution_intent"] = execution_intent.to_dict()

        structured_plan = StructuredPlan.create(goal=goal, steps=steps, metadata=plan_meta)
        if execution_intent:
            structured_plan.execution_intent = execution_intent
        return structured_plan

    def replan(
        self,
        previous_plan: StructuredPlan,
        failed_step: PlanStep,
        evidence: str,
        reason: str,
    ) -> StructuredPlan:
        """
        Proposes a revised StructuredPlan when previous plan is invalidated by evidence.
        """
        completed_steps = [s.id for s in previous_plan.steps if s.status == PlanStepState.COMPLETED]
        prev_summary = {
            "plan_id": previous_plan.plan_id,
            "goal": previous_plan.goal,
            "revision": previous_plan.revision,
            "completed_steps": completed_steps,
            "failed_step": failed_step.id,
            "failed_step_objective": failed_step.objective,
        }

        replan_prompt = (
            f"{SYSTEM_PLANNING_PROMPT}\n\n"
            f"REPLANNING REQUIRED FOR OBJECTIVE: {previous_plan.goal}\n"
            f"REVISION REASON: {reason}\n"
            f"COMPLETED STEPS: {completed_steps}\n"
            f"FAILED STEP: {failed_step.id} ({failed_step.objective})\n\n"
            f"EVIDENCE OF INVALIDATION:\n<invalidation_evidence>\n{evidence[:1500]}\n</invalidation_evidence>\n\n"
            "Produce a revised JSON plan containing remaining steps to accomplish the goal:"
        )

        response_text = self.llm_client.generate(replan_prompt)
        plan_dict = self._parse_json_response(response_text, fallback_goal=previous_plan.goal)

        new_steps: List[PlanStep] = []
        for sd in plan_dict.get("steps", []):
            new_steps.append(PlanStep.from_dict(sd))

        if not new_steps:
            new_steps = [
                PlanStep(
                    id="step_replan_1",
                    objective=f"Corrected step for objective: {previous_plan.goal}",
                    dependencies=[],
                    allowed_tools=["list_files", "read_files", "search", "run_tests"],
                    affected_paths=failed_step.affected_paths,
                    verification_criteria=["Corrected implementation verified"],
                )
            ]

        new_revision_idx = previous_plan.revision + 1
        rev_record = PlanRevision(
            revision=new_revision_idx,
            reason=reason,
            previous_plan_summary=prev_summary,
            triggering_evidence=evidence[:1000],
        )

        revisions = list(previous_plan.revisions) + [rev_record]
        now = datetime.now(timezone.utc).isoformat()

        # Fix Requirement 11: Candidate plan MUST NOT inherit active approval_request_id
        meta = dict(previous_plan.metadata)
        if "approval_request_id" in meta:
            meta["superseded_approval_request_id"] = meta.pop("approval_request_id")

        return StructuredPlan(
            plan_id=previous_plan.plan_id,
            goal=previous_plan.goal,
            steps=new_steps,
            state=PlanState.DRAFT,
            revision=new_revision_idx,
            created_at=previous_plan.created_at,
            updated_at=now,
            revisions=revisions,
            metadata=meta,
        )

    def _parse_json_response(self, text: str, fallback_goal: str) -> Dict[str, Any]:
        """Extracts and parses JSON object from model response."""
        if not text or not text.strip():
            return {"goal": fallback_goal, "steps": []}

        clean_text = text.strip()

        # Extract markdown fenced code blocks if present
        json_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean_text, re.DOTALL)
        if json_match:
            clean_text = json_match.group(1).strip()
        else:
            block_match = re.search(r"(\{.*\})", clean_text, re.DOTALL)
            if block_match:
                clean_text = block_match.group(1).strip()

        try:
            parsed = json.loads(clean_text)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

        return {"goal": fallback_goal, "steps": []}
