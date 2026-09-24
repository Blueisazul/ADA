"""
ADA Phase J.2 Deterministic Goal Evaluator.
Evaluates a Goal against an EvidenceBundle to produce a GoalEvaluationResult.
Strictly read-only, deterministic, pure function without direct filesystem, Git, shell, or runtime access.
"""

from abc import ABC, abstractmethod
import datetime
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from ada.domain.goal import (
    Goal,
    GoalStatus,
    AcceptanceCriterion,
    AcceptanceCriteriaType,
    CriterionStatus,
    CriterionEvaluation,
    RecommendedAction,
    GoalEvaluationResult,
)
from ada.recovery.evidence import EvidenceBundle, WorkspaceFact, GitFact, CheckpointFact


class GoalEvaluator(ABC):
    """
    Abstract interface for Goal evaluation.
    Consumes Goal and EvidenceBundle to evaluate criteria satisfaction.
    """

    @abstractmethod
    def evaluate(
        self,
        goal: Goal,
        evidence: EvidenceBundle,
    ) -> GoalEvaluationResult:
        """Evaluates goal criteria against evidence bundle."""
        pass


class DeterministicGoalEvaluator(GoalEvaluator):
    """
    Deterministic, read-only implementation of GoalEvaluator.
    Consumes Goal and EvidenceBundle exclusively.
    Zero external side-effects, zero network/VCS/filesystem/runtime calls.
    """

    UNSUPPORTED_KEYWORDS = (
        "do not modify",
        "don't modify",
        "keep unchanged",
        "unmodified",
        "improve",
        "refactor",
        "make secure",
    )

    PRESERVATION_KEYWORDS = (
        "do not delete",
        "don't delete",
        "do not remove",
        "don't remove",
        "should remain",
        "must remain",
    )

    NEGATIVE_KEYWORDS = (
        "do not create",
        "don't create",
        "must not exist",
        "should not exist",
        "remove",
        "delete",
        "clean up",
        "purge",
        "should be removed",
    )

    def evaluate(
        self,
        goal: Goal,
        evidence: EvidenceBundle,
    ) -> GoalEvaluationResult:
        """
        Deterministically evaluates a Goal against an EvidenceBundle.
        """
        if not isinstance(goal, Goal):
            raise TypeError("goal must be an instance of Goal")
        if not isinstance(evidence, EvidenceBundle):
            raise TypeError("evidence must be an instance of EvidenceBundle")

        evaluated_at = datetime.datetime.now(datetime.timezone.utc).isoformat()

        if not goal.criteria:
            # Conservative result for empty criteria: empty criteria cannot be FULFILLED by absence of evidence
            return GoalEvaluationResult(
                goal_id=goal.goal_id,
                status=GoalStatus.UNKNOWN,
                evaluations=(),
                missing_requirements=(),
                rationale="Goal has no acceptance criteria defined; cannot evaluate fulfillment.",
                evaluation_mode="DETERMINISTIC",
                recommended_action=RecommendedAction.WAIT_FOR_USER,
                evaluated_at=evaluated_at,
            )

        evaluations_list: List[CriterionEvaluation] = []
        for crit in goal.criteria:
            crit_eval = self._evaluate_criterion(crit, evidence)
            evaluations_list.append(crit_eval)

        evaluations = tuple(evaluations_list)

        # Classify criteria statuses
        satisfied_count = sum(1 for e in evaluations if e.status == CriterionStatus.SATISFIED)
        unsatisfied_count = sum(1 for e in evaluations if e.status == CriterionStatus.UNSATISFIED)
        unknown_count = sum(1 for e in evaluations if e.status == CriterionStatus.UNKNOWN)
        total_count = len(evaluations)

        # Collect missing requirements (IDs of unsatisfied or unknown criteria)
        missing_reqs = tuple(
            e.criterion_id for e in evaluations if e.status in (CriterionStatus.UNSATISFIED, CriterionStatus.UNKNOWN)
        )

        # Determine overall GoalStatus deterministically
        if satisfied_count == total_count and total_count > 0:
            status = GoalStatus.FULFILLED
            rec_action = RecommendedAction.COMPLETE
            rationale = f"All {total_count} acceptance criteria satisfied by concrete evidence."
        elif unsatisfied_count > 0 and satisfied_count == 0:
            status = GoalStatus.UNFULFILLED
            rec_action = RecommendedAction.REPLAN
            rationale = f"Evidence demonstrates {unsatisfied_count} criterion/criteria failed."
        elif unknown_count == total_count:
            status = GoalStatus.UNKNOWN
            rec_action = RecommendedAction.WAIT_FOR_USER
            rationale = f"Insufficient evidence to evaluate any of the {total_count} criteria."
        else:
            # Mixed states (some SATISFIED, some UNSATISFIED or UNKNOWN)
            status = GoalStatus.PARTIALLY_FULFILLED
            if unsatisfied_count > 0:
                rec_action = RecommendedAction.REPLAN
                rationale = f"Partial fulfillment: {satisfied_count} satisfied, {unsatisfied_count} unsatisfied, {unknown_count} unknown."
            else:
                rec_action = RecommendedAction.WAIT_FOR_USER
                rationale = f"Partial fulfillment: {satisfied_count} satisfied, {unknown_count} awaiting evidence."

        return GoalEvaluationResult(
            goal_id=goal.goal_id,
            status=status,
            evaluations=evaluations,
            missing_requirements=missing_reqs,
            rationale=rationale,
            evaluation_mode="DETERMINISTIC",
            recommended_action=rec_action,
            evaluated_at=evaluated_at,
        )

    def _evaluate_criterion(
        self,
        criterion: AcceptanceCriterion,
        evidence: EvidenceBundle,
    ) -> CriterionEvaluation:
        cid = criterion.criterion_id

        ver_eval: Optional[Tuple[CriterionStatus, str, str]] = None  # (status, rationale, ver_key)
        ws_eval: Optional[Tuple[CriterionStatus, str, str]] = None   # (status, rationale, path_key)
        git_eval: Optional[Tuple[CriterionStatus, str, str]] = None  # (status, rationale, git_key)

        # 1. Check verification_facts by direct criterion_id or content
        if evidence.verification_facts:
            ver_facts = evidence.verification_facts
            if cid in ver_facts:
                v_entry = ver_facts[cid]
                st, rat = self._extract_status_from_ver_fact(v_entry, cid)
                ver_eval = (st, rat, f"verification:{cid}")
            else:
                for vk, vv in ver_facts.items():
                    if (isinstance(vv, dict) and vv.get("criterion_id") == cid) or (
                        hasattr(vv, "criterion_id") and getattr(vv, "criterion_id") == cid
                    ):
                        st, rat = self._extract_status_from_ver_fact(vv, cid)
                        ver_eval = (st, rat, f"verification:{vk}")
                        break

        # 2. Check workspace_facts using exact path token matching
        if evidence.workspace_facts:
            ws_facts = evidence.workspace_facts
            if cid in ws_facts:
                wf = ws_facts[cid]
                st, rat = self._evaluate_workspace_fact(criterion, wf.path, wf.exists)
                ws_eval = (st, rat, f"workspace:{wf.path}")
            else:
                matched_path = self._match_exact_path_in_description(criterion.description, ws_facts)
                if matched_path:
                    wf = ws_facts[matched_path]
                    st, rat = self._evaluate_workspace_fact(criterion, matched_path, wf.exists)
                    ws_eval = (st, rat, f"workspace:{matched_path}")

        # 3. Check git_fact if description contains explicit git clean/uncommitted keywords
        if evidence.git_fact and evidence.git_fact.is_repository:
            gf = evidence.git_fact
            desc_lower = criterion.description.lower()
            if "git clean" in desc_lower or "uncommitted" in desc_lower or "clean git" in desc_lower:
                if gf.is_clean:
                    git_eval = (CriterionStatus.SATISFIED, f"Git repository is clean at {gf.head_sha}.", "git:status")
                else:
                    git_eval = (
                        CriterionStatus.UNSATISFIED,
                        f"Git repository has uncommitted changes (modified: {len(gf.uncommitted_modified)}, untracked: {len(gf.uncommitted_untracked)}).",
                        "git:status",
                    )

        # Reconcile evaluations across evidence types to handle contradictions
        eval_sources = [e for e in (ver_eval, ws_eval, git_eval) if e is not None]

        if not eval_sources:
            return CriterionEvaluation(
                criterion_id=cid,
                status=CriterionStatus.UNKNOWN,
                evidence_ids=(),
                rationale="Unsupported semantic criterion or missing evidence; requires explicit verification fact or deterministic path matching.",
            )

        # Check for contradictions among non-UNKNOWN evidence sources
        non_unknown_statuses = set(e[0] for e in eval_sources if e[0] != CriterionStatus.UNKNOWN)
        if len(non_unknown_statuses) > 1:
            # Contradiction detected (e.g. SATISFIED in verification vs UNSATISFIED in workspace)
            all_evidence_ids = tuple(e[2] for e in eval_sources)
            return CriterionEvaluation(
                criterion_id=cid,
                status=CriterionStatus.UNKNOWN,
                evidence_ids=all_evidence_ids,
                rationale="Contradictory evidence detected between verification and workspace facts.",
            )

        # If consistent, return the primary evaluation (verification preferred over workspace/git)
        primary_eval = eval_sources[0]
        all_evidence_ids = tuple(e[2] for e in eval_sources)
        return CriterionEvaluation(
            criterion_id=cid,
            status=primary_eval[0],
            evidence_ids=all_evidence_ids,
            rationale=primary_eval[1],
        )

    def _match_exact_path_in_description(
        self,
        description: str,
        workspace_facts: Dict[str, WorkspaceFact],
    ) -> Optional[str]:
        """
        Finds an exact, non-ambiguous path match in description.
        Prevents substring aliasing (e.g. prevents 'doc/config.md' matching inside 'doc/config.md.bak').
        """
        sorted_paths = sorted(workspace_facts.keys(), key=len, reverse=True)
        for path in sorted_paths:
            escaped_path = re.escape(path)
            pattern = r'(?:^|[\s"`\'()\[\]<>,:])' + escaped_path + r'(?:$|[\s"`\'()\[\]<>,:])'
            if re.search(pattern, description):
                return path
        return None

    def _evaluate_workspace_fact(
        self,
        criterion: AcceptanceCriterion,
        path: str,
        exists: bool,
    ) -> Tuple[CriterionStatus, str]:
        """
        Evaluates workspace file existence taking preservation, negative criteria,
        and modification intent into account.
        """
        desc_lower = criterion.description.lower()

        # 1. Check for unsupported modification/integrity requirements
        if any(kw in desc_lower for kw in self.UNSUPPORTED_KEYWORDS):
            return (
                CriterionStatus.UNKNOWN,
                f"Workspace path '{path}' identified, but modification/integrity requirement cannot be verified from file presence alone.",
            )

        # 2. Check for preservation intent
        has_preservation = any(kw in desc_lower for kw in self.PRESERVATION_KEYWORDS)

        # 3. Check for negative existence intent (excluding preservation phrases)
        desc_without_preservation = desc_lower
        for pkw in self.PRESERVATION_KEYWORDS:
            desc_without_preservation = desc_without_preservation.replace(pkw, "")

        has_unnegated_negative = any(nkw in desc_without_preservation for nkw in self.NEGATIVE_KEYWORDS)

        # Handle conflicting ambiguous signals (e.g. "Do not remove src/main.py; delete src/main.py")
        if has_preservation and has_unnegated_negative:
            if not ("ensure" in desc_lower or "exist" in desc_lower or "remain" in desc_lower):
                return (
                    CriterionStatus.UNKNOWN,
                    f"Ambiguous conflicting intent detected in criterion description for '{path}'.",
                )

        if has_preservation:
            if exists:
                return (
                    CriterionStatus.SATISFIED,
                    f"Path '{path}' exists in workspace, fulfilling preservation requirement.",
                )
            else:
                return (
                    CriterionStatus.UNKNOWN,
                    f"Path '{path}' does not exist in workspace; preservation requirement cannot be verified from file absence.",
                )

        if has_unnegated_negative:
            if exists:
                return (
                    CriterionStatus.UNSATISFIED,
                    f"Path '{path}' exists in workspace, violating negative requirement.",
                )
            else:
                return (
                    CriterionStatus.SATISFIED,
                    f"Path '{path}' does not exist in workspace, fulfilling negative requirement.",
                )

        # Default Positive Existence
        if exists:
            return (
                CriterionStatus.SATISFIED,
                f"Workspace path '{path}' verified present.",
            )
        else:
            return (
                CriterionStatus.UNSATISFIED,
                f"Workspace path '{path}' verified absent.",
            )

    def _extract_status_from_ver_fact(self, fact: Any, cid: str) -> Tuple[CriterionStatus, str]:
        if isinstance(fact, bool):
            if fact:
                return CriterionStatus.SATISFIED, f"Verification fact for {cid} is True."
            return CriterionStatus.UNSATISFIED, f"Verification fact for {cid} is False."

        if isinstance(fact, dict):
            passed = fact.get("passed", fact.get("success", fact.get("status") == "PASSED"))
            message = fact.get("message", fact.get("details", f"Verification fact dict for {cid}."))
            if passed:
                return CriterionStatus.SATISFIED, f"Verification passed: {message}"
            return CriterionStatus.UNSATISFIED, f"Verification failed: {message}"

        if hasattr(fact, "passed") or hasattr(fact, "success") or hasattr(fact, "status"):
            passed = getattr(fact, "passed", getattr(fact, "success", getattr(fact, "status", None) == "PASSED"))
            message = getattr(fact, "message", getattr(fact, "details", f"Verification result object for {cid}."))
            if passed:
                return CriterionStatus.SATISFIED, f"Verification passed: {message}"
            return CriterionStatus.UNSATISFIED, f"Verification failed: {message}"

        return CriterionStatus.UNKNOWN, f"Unrecognized verification fact format for {cid}."
