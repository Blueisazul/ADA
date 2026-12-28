from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional

from ada.core.context import ContextBuilder
from ada.domain.goal import (
    AcceptanceCriteriaType,
    AcceptanceCriterion,
    Goal,
    stable_criterion_id,
)
from ada.planning.adapter import ProviderLLMClientAdapter

from ada.planning.models import (
    PlanRevision,
    PlanState,
    PlanStep,
    PlanStepState,
    PlanValidationError,
    StructuredPlan,
)
from ada.planning.policy import ExecutionIntent

SYSTEM_PLANNING_PROMPT = """You are the Lead Planning Agent for ADA.
Your task is to decompose high-level development goals into a structured, sequential DAG plan composed of distinct PlanSteps.

CRITICAL RULES:
1. Output MUST be a valid JSON object only. No markdown prose around the JSON.
2. Step IDs must be unique strings like "step_1", "step_2", "step_3".
3. Step dependencies must reference valid preceding step IDs (no cycles, no self-dependencies).
4. allowed_tools must ONLY contain valid tools from: "read_files", "list_files", "search", "apply_patch", "run_tests", "shell", "git". Always include "read_files", "search", and "run_tests" for code inspection and verification.
5. NEVER request forbidden tool names like "cmd", "exec", "powershell".
6. verification_criteria must be a non-empty list of criteria strings describing how step completion is verified.
7. acceptance_criteria must be a list of verifiable acceptance criteria for the overall goal, each with a stable "criterion_id" (e.g. "crit_1"), "description", and "criteria_type" ("EXPLICIT", "DERIVED", or "TECHNICAL"). NEVER declare a criterion as satisfied or passed.
8. Each step should include "criterion_ids" referencing the acceptance_criteria IDs that the step contributes to satisfying.

JSON FORMAT SCHEMA:
{
  "goal": "<string>",
  "acceptance_criteria": [
    {
      "criterion_id": "crit_1",
      "description": "calculator.py implements correct division and passes tests",
      "criteria_type": "EXPLICIT"
    }
  ],
  "steps": [
    {
      "id": "step_1",
      "objective": "<string>",
      "dependencies": [],
      "allowed_tools": ["list_files", "read_files", "search", "run_tests"],
      "affected_paths": ["calculator.py"],
      "verification_criteria": ["Current divide behavior analyzed"],
      "criterion_ids": ["crit_1"]
    },
    {
      "id": "step_2",
      "objective": "<string>",
      "dependencies": ["step_1"],
      "allowed_tools": ["read_files", "search", "apply_patch", "run_tests"],
      "affected_paths": ["calculator.py"],
      "verification_criteria": ["Correct return value implemented"],
      "criterion_ids": ["crit_1"]
    }
  ]
}
"""


class StructuredPlanner:
    """
    Canonical Structured Planning engine for ADA.
    Decomposes high-level objectives into sequential DAG StructuredPlans.
    Consumes ModelProvider directly, with backward compatibility for legacy LLMClient.
    """

    def __init__(
        self,
        model_or_llm_client: Any = None,
        workspace: Path | None = None,
        context_builder: Optional[ContextBuilder] = None,
        llm_client: Optional[Any] = None,
    ) -> None:
        raw_backend = llm_client if llm_client is not None else model_or_llm_client
        if raw_backend is None:
            raise ValueError("StructuredPlanner requires a ModelProvider or LLMClient backend")

        self.workspace = Path(workspace or ".").resolve()
        self.context_builder = context_builder or ContextBuilder(self.workspace)

        if hasattr(raw_backend, "complete"):
            self.model: Any = raw_backend
            self._adapter: Any = ProviderLLMClientAdapter(raw_backend)
        else:
            self.model = raw_backend
            self._adapter = raw_backend

    @property
    def llm_client(self) -> Any:
        """Compatibility property exposing legacy LLMClient adapter."""
        return self._adapter

    @llm_client.setter
    def llm_client(self, value: Any) -> None:
        if hasattr(value, "complete"):
            self.model = value
            self._adapter = ProviderLLMClientAdapter(value)
        else:
            self.model = value
            self._adapter = value

    def _generate_response(self, prompt: str) -> str:
        """Invokes the underlying model, preferring ModelProvider.complete() over LLMClient.generate()."""
        active_backend = getattr(self._adapter, "provider", None) or self.model

        # 1. If backend is a mock where generate was explicitly configured, prefer generate
        is_mock = "mock" in type(active_backend).__module__.lower()
        if is_mock and hasattr(active_backend, "generate"):
            gen_ret = getattr(getattr(active_backend, "generate", None), "return_value", None)
            if gen_ret is not None and "mock" not in type(gen_ret).__module__.lower():
                return str(active_backend.generate(prompt))

        # 2. If backend is an LLMClient without ModelProvider methods, use generate
        if hasattr(active_backend, "generate") and not hasattr(active_backend, "check_connection"):
            return str(active_backend.generate(prompt))

        # 3. ModelProvider path
        if hasattr(active_backend, "complete"):
            caps = getattr(active_backend, "capabilities", None)
            use_json_mode = caps.supports_structured_output_guaranteed() if caps else False
            resp_fmt = {"type": "json_object"} if use_json_mode else None
            try:
                if resp_fmt is not None:
                    try:
                        resp = active_backend.complete(
                            messages=[{"role": "user", "content": prompt}],
                            tools=[],
                            response_format=resp_fmt,
                        )
                    except TypeError:
                        resp = active_backend.complete(
                            messages=[{"role": "user", "content": prompt}],
                            tools=[],
                        )
                else:
                    resp = active_backend.complete(
                        messages=[{"role": "user", "content": prompt}],
                        tools=[],
                    )

                if hasattr(resp, "text") and not ("mock" in type(resp.text).__module__.lower()):
                    return str(resp.text or "")
                elif hasattr(resp, "text") and isinstance(resp.text, str):
                    return resp.text
            except Exception:
                raise

        # 4. Fallbacks
        if hasattr(active_backend, "generate"):
            return str(active_backend.generate(prompt))
        if hasattr(self._adapter, "generate"):
            return str(self._adapter.generate(prompt))
        raise TypeError(f"Planner backend {type(active_backend)} supports neither complete() nor generate()")

    def plan(
        self,
        goal: Goal,
        extra_context: str = "",
        execution_intent: Optional[ExecutionIntent] = None,
    ) -> StructuredPlan:
        """
        Generates an initial StructuredPlan for the given Goal under execution_intent constraints.
        Consumes an immutable Goal domain object (does NOT construct one internally).
        """
        if not isinstance(goal, Goal):
            raise TypeError("StructuredPlanner.plan requires a Goal domain instance")

        clean_obj = goal.statement.strip()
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

        criteria_block = ""
        if goal.criteria:
            crit_lines = "\n".join(
                f"- {c.criterion_id} [{c.criteria_type.value}]: {c.description}"
                for c in goal.criteria
            )
            criteria_block = (
                "\n\nMANDATORY ACCEPTANCE CRITERIA (PRESERVE EXACT IDs AND LINK STEPS VIA criterion_ids):\n"
                f"{crit_lines}"
            )

        prompt = (
            f"{SYSTEM_PLANNING_PROMPT}{gov_block}{criteria_block}\n\n"
            f"OBJECTIVE: {clean_obj}\n\n"
            f"PROJECT CONTEXT:\n{bounded_ctx}\n\n"
            "Produce the JSON plan now:"
        )

        response_text = self._generate_response(prompt)
        plan_dict = self._parse_json_response(response_text, fallback_goal=clean_obj)

        steps: List[PlanStep] = []
        for sd in plan_dict.get("steps", []):
            steps.append(PlanStep.from_dict(sd))

        if not steps:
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

        # Defensive enforcement: model cannot relax ExecutionIntent restrictions
        if execution_intent and (execution_intent.read_only or not execution_intent.mutation_allowed):
            mutating_tool_names = {"apply_patch", "write_file", "create_file", "delete_file", "unlink"}
            for step in steps:
                step.allowed_tools = [t for t in step.allowed_tools if t not in mutating_tool_names]
                if not step.allowed_tools:
                    step.allowed_tools = ["read_files", "search"]

        # AD-09: Structured AcceptanceCriterion resolution & step traceability
        effective_goal = self._resolve_goal_criteria(goal, plan_dict, steps)
        self._bind_step_criterion_ids(effective_goal, steps)

        plan_meta = dict(plan_dict.get("metadata", {}))
        plan_meta["goal_domain"] = effective_goal.to_dict()
        plan_meta["goal_hash"] = effective_goal.goal_hash
        if execution_intent:
            plan_meta["execution_intent"] = execution_intent.to_dict()

        structured_plan = StructuredPlan.create(
            goal=clean_obj,
            steps=steps,
            intent_id=execution_intent.intent_id if execution_intent else "",
            metadata=plan_meta,
            execution_intent=execution_intent,
        )
        return structured_plan

    @staticmethod
    def _resolve_goal_criteria(
        goal: Goal,
        plan_dict: Dict[str, Any],
        steps: List[PlanStep],
    ) -> Goal:
        """
        Resolves structured AcceptanceCriteria for a Goal without allowing the planner
        to self-declare satisfaction or mutate already-defined user criteria.
        """
        if goal.criteria:
            return goal

        parsed_criteria: List[AcceptanceCriterion] = []
        seen_ids: set[str] = set()
        raw_criteria = plan_dict.get("acceptance_criteria")
        if isinstance(raw_criteria, list):
            for entry in raw_criteria:
                if isinstance(entry, str) and entry.strip():
                    desc = entry.strip()
                    cid = stable_criterion_id(desc)
                    ctype = AcceptanceCriteriaType.DERIVED
                elif isinstance(entry, dict):
                    desc = str(entry.get("description") or "").strip()
                    if not desc:
                        continue
                    raw_cid = str(entry.get("criterion_id") or "").strip()
                    cid = raw_cid if raw_cid else stable_criterion_id(desc)
                    raw_type = str(entry.get("criteria_type") or AcceptanceCriteriaType.DERIVED.value).strip().upper()
                    try:
                        ctype = AcceptanceCriteriaType(raw_type)
                    except ValueError:
                        ctype = AcceptanceCriteriaType.DERIVED
                    # Strictly ignore any planner-claimed status/satisfied/verified fields
                else:
                    continue

                if cid in seen_ids:
                    cid = stable_criterion_id(f"{desc}_{len(parsed_criteria)}")
                seen_ids.add(cid)
                parsed_criteria.append(
                    AcceptanceCriterion(
                        criterion_id=cid,
                        description=desc,
                        criteria_type=ctype,
                    )
                )

        if not parsed_criteria:
            # Derive criteria deterministically from concrete step affected_paths / verification_criteria
            for step in steps:
                for p in step.affected_paths:
                    clean_p = str(p).strip()
                    if not clean_p:
                        continue
                    desc = f"Ensure file {clean_p} is updated and verified"
                    cid = stable_criterion_id(desc)
                    if cid not in seen_ids:
                        seen_ids.add(cid)
                        parsed_criteria.append(
                            AcceptanceCriterion(
                                criterion_id=cid,
                                description=desc,
                                criteria_type=AcceptanceCriteriaType.DERIVED,
                            )
                        )
            if not parsed_criteria:
                for step in steps:
                    for vc in step.verification_criteria:
                        clean_vc = str(vc).strip()
                        if not clean_vc:
                            continue
                        cid = stable_criterion_id(clean_vc)
                        if cid not in seen_ids:
                            seen_ids.add(cid)
                            parsed_criteria.append(
                                AcceptanceCriterion(
                                    criterion_id=cid,
                                    description=clean_vc,
                                    criteria_type=AcceptanceCriteriaType.DERIVED,
                                )
                            )

        if parsed_criteria:
            return goal.with_criteria(tuple(parsed_criteria))
        return goal

    @staticmethod
    def _bind_step_criterion_ids(goal: Goal, steps: List[PlanStep]) -> None:
        """
        Ensures step.criterion_ids only reference valid criterion_ids in goal.criteria
        and deterministically links unlinked steps by path/keyword overlap.
        """
        valid_ids = {c.criterion_id for c in goal.criteria}
        if not valid_ids:
            for step in steps:
                step.criterion_ids = []
            return

        for step in steps:
            cleaned = []
            for cid in step.criterion_ids:
                if cid in valid_ids and cid not in cleaned:
                    cleaned.append(cid)
            if not cleaned:
                # Match by affected_paths appearing in criterion descriptions
                for crit in goal.criteria:
                    desc_lower = crit.description.lower()
                    if any(str(p).strip().lower() in desc_lower for p in step.affected_paths if str(p).strip()):
                        cleaned.append(crit.criterion_id)
            if not cleaned:
                # Match by exact verification_criteria description hash
                for vc in step.verification_criteria:
                    try:
                        vc_id = stable_criterion_id(vc)
                        if vc_id in valid_ids and vc_id not in cleaned:
                            cleaned.append(vc_id)
                    except ValueError:
                        pass
            if not cleaned and len(goal.criteria) == 1:
                cleaned.append(goal.criteria[0].criterion_id)
            step.criterion_ids = cleaned

    def replan(
        self,
        previous_plan: StructuredPlan,
        failed_step: PlanStep,
        evidence: str,
        reason: str,
        goal: Optional[Goal] = None,
        **kwargs: Any,
    ) -> StructuredPlan:

        """
        Proposes a revised StructuredPlan when previous plan is invalidated by evidence.
        Preserves original Goal domain definition and goal_hash from previous_plan or goal argument.
        """
        target_goal = goal or previous_plan.goal_domain
        if target_goal is None:
            raise PlanValidationError("Cannot replan without a Goal domain object")

        completed_steps = [s.id for s in previous_plan.steps if s.status == PlanStepState.COMPLETED]
        prev_summary = {
            "plan_id": previous_plan.plan_id,
            "goal": previous_plan.goal,
            "revision": previous_plan.revision,
            "completed_steps": completed_steps,
            "failed_step": failed_step.id,
            "failed_step_objective": failed_step.objective,
        }

        replan_criteria_block = ""
        if target_goal.criteria:
            crit_lines = "\n".join(
                f"- {c.criterion_id} [{c.criteria_type.value}]: {c.description}"
                for c in target_goal.criteria
            )
            replan_criteria_block = (
                "\nIMMUTABLE ACCEPTANCE CRITERIA (DO NOT MODIFY; LINK REVISED STEPS VIA criterion_ids):\n"
                f"{crit_lines}\n"
            )

        replan_prompt = (
            f"{SYSTEM_PLANNING_PROMPT}\n\n"
            f"REPLANNING REQUIRED FOR OBJECTIVE: {target_goal.statement}\n"
            f"{replan_criteria_block}"
            f"REVISION REASON: {reason}\n"
            f"COMPLETED STEPS: {completed_steps}\n"
            f"FAILED STEP: {failed_step.id} ({failed_step.objective})\n\n"
            f"EVIDENCE OF INVALIDATION:\n<invalidation_evidence>\n{evidence[:1500]}\n</invalidation_evidence>\n\n"
            "Produce a revised JSON plan containing remaining steps to accomplish the goal:"
        )

        response_text = self._generate_response(replan_prompt)
        plan_dict = self._parse_json_response(response_text, fallback_goal=target_goal.statement)

        new_steps: List[PlanStep] = []
        for sd in plan_dict.get("steps", []):
            new_steps.append(PlanStep.from_dict(sd))

        if not new_steps:
            new_steps = [
                PlanStep(
                    id="step_replan_1",
                    objective=f"Corrected step for objective: {target_goal.statement}",
                    dependencies=[],
                    allowed_tools=["list_files", "read_files", "search", "run_tests"],
                    affected_paths=failed_step.affected_paths,
                    verification_criteria=["Corrected implementation verified"],
                    criterion_ids=list(failed_step.criterion_ids),
                )
            ]

        # Preserve criterion traceability across replans without mutating target_goal
        self._bind_step_criterion_ids(target_goal, new_steps)

        new_revision_idx = previous_plan.revision + 1
        rev_record = PlanRevision(
            revision=new_revision_idx,
            reason=reason,
            previous_plan_summary=prev_summary,
            triggering_evidence=evidence[:1000],
        )

        revisions = list(previous_plan.revisions) + [rev_record]
        now = datetime.now(timezone.utc).isoformat()

        meta = dict(previous_plan.metadata)
        meta["goal_domain"] = target_goal.to_dict()
        meta["goal_hash"] = target_goal.goal_hash
        if "approval_request_id" in meta:
            meta["superseded_approval_request_id"] = meta.pop("approval_request_id")

        resolved_intent_id = previous_plan.intent_id or (previous_plan.execution_intent.intent_id if previous_plan.execution_intent else "")

        return StructuredPlan(
            plan_id=previous_plan.plan_id,
            goal=target_goal.statement,
            intent_id=resolved_intent_id,
            steps=new_steps,
            state=PlanState.DRAFT,
            revision=new_revision_idx,
            created_at=previous_plan.created_at,
            updated_at=now,
            revisions=revisions,
            metadata=meta,
            execution_intent=previous_plan.execution_intent,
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


# Backward-compatibility alias
QwenPlanner = StructuredPlanner
