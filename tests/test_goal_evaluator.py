"""
Unit tests for ADA Phase J.2 Goal Evaluator layer.
Verifies GoalEvaluator and DeterministicGoalEvaluator against mandatory test scenarios A through P and adversarial polarity tests A through J.
"""

import pytest
from typing import Dict, Any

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
from ada.recovery.evidence import EvidenceBundle, WorkspaceFact, GitFact
from ada.evaluation.evaluator import DeterministicGoalEvaluator


@pytest.fixture
def evaluator():
    return DeterministicGoalEvaluator()


def test_scenario_a_positive_existence(evaluator):
    """A. Positive existence: 'ensure X exists' + X exists -> SATISFIED."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_pos_01",
        description="Ensure file src/main.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="File check", user_request="Add main.py", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=True)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.FULFILLED
    assert result.evaluations[0].status == CriterionStatus.SATISFIED


def test_scenario_b_negative_existence(evaluator):
    """B. Negative existence: 'ensure X exists' + X missing -> UNSATISFIED."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_neg_01",
        description="Ensure file src/main.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="File check", user_request="Add main.py", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=False)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.UNFULFILLED
    assert result.evaluations[0].status == CriterionStatus.UNSATISFIED


def test_scenario_c_remove_existing_file(evaluator):
    """C. Remove existing file: 'remove file X' + X exists -> UNSATISFIED."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_rm_01",
        description="Remove legacy file cache.tmp",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Cleanup", user_request="Remove cache.tmp", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"cache.tmp": WorkspaceFact(path="cache.tmp", exists=True)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.UNFULFILLED
    assert result.evaluations[0].status == CriterionStatus.UNSATISFIED


def test_scenario_d_remove_absent_file(evaluator):
    """D. Remove absent file: 'remove file X' + X missing -> SATISFIED."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_rm_02",
        description="Remove legacy file cache.tmp",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Cleanup", user_request="Remove cache.tmp", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"cache.tmp": WorkspaceFact(path="cache.tmp", exists=False)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.FULFILLED
    assert result.evaluations[0].status == CriterionStatus.SATISFIED


def test_scenario_e_do_not_create_existing_file(evaluator):
    """E. Do-not-create existing file: 'do not create file X' + X exists -> UNSATISFIED."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_dnc_01",
        description="Do not create build/error.log",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="No logs", user_request="Do not log error file", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"build/error.log": WorkspaceFact(path="build/error.log", exists=True)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.UNFULFILLED
    assert result.evaluations[0].status == CriterionStatus.UNSATISFIED


def test_scenario_f_do_not_create_absent_file(evaluator):
    """F. Do-not-create absent file: 'do not create file X' + X missing -> SATISFIED."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_dnc_02",
        description="Do not create build/error.log",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="No logs", user_request="Do not log error file", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"build/error.log": WorkspaceFact(path="build/error.log", exists=False)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.FULFILLED
    assert result.evaluations[0].status == CriterionStatus.SATISFIED


def test_scenario_g_path_alias_substrings(evaluator):
    """G. Path alias/substrings: 'doc/config.md' should NOT match inside 'doc/config.md.bak' accidentally."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_path_01",
        description="Update file doc/config.md",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Doc update", user_request="Update doc/config.md", criteria=(c1,))

    # Only doc/config.md.bak exists in workspace facts, not doc/config.md
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"doc/config.md.bak": WorkspaceFact(path="doc/config.md.bak", exists=True)},
    )
    result = evaluator.evaluate(goal, evidence)

    # Must NOT match doc/config.md.bak accidentally! Returns UNKNOWN
    assert result.evaluations[0].status == CriterionStatus.UNKNOWN


def test_scenario_h_contradictory_evidence(evaluator):
    """H. Contradictory verification/workspace evidence -> UNKNOWN."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_contra_01",
        description="File src/app.py exists and verified",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="App check", user_request="Check app.py", criteria=(c1,))

    # verification_facts says SATISFIED (passed=True), but workspace_facts says file is missing (exists=False)
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        verification_facts={"crit_contra_01": {"passed": True, "criterion_id": "crit_contra_01"}},
        workspace_facts={"src/app.py": WorkspaceFact(path="src/app.py", exists=False)},
    )
    result = evaluator.evaluate(goal, evidence)

    # Contradiction causes evaluation to produce UNKNOWN, avoiding false SATISFIED
    assert result.status == GoalStatus.UNKNOWN
    assert result.evaluations[0].status == CriterionStatus.UNKNOWN
    assert "Contradictory evidence" in result.evaluations[0].rationale


def test_scenario_i_evidence_traceability(evaluator):
    """I. Evidence traceability: evidence_ids correspond to facts in bundle."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_tr_01",
        description="Check file ada/domain/goal.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Check goal", user_request="Check goal.py", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
        workspace_facts={"ada/domain/goal.py": WorkspaceFact(path="ada/domain/goal.py", exists=True)},
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.evaluations[0].evidence_ids == ("workspace:ada/domain/goal.py",)


def test_scenario_j_unsupported_semantic_criterion(evaluator):
    """J. Unsupported semantic criterion -> UNKNOWN."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_sem_01",
        description="Implement clean architecture and high quality code",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Quality check", user_request="Write clean code", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s1",
        collected_at="2026-09-24T12:00:00Z",
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.UNKNOWN
    assert result.evaluations[0].status == CriterionStatus.UNKNOWN
    assert "Unsupported semantic criterion" in result.evaluations[0].rationale


def test_scenario_k_evaluator_read_only(evaluator, monkeypatch):
    """K. Evaluator read-only: does not mutate goal or evidence."""
    def forbidden_mutation(*args, **kwargs):
        raise RuntimeError("Illegal mutation attempted!")

    c1 = AcceptanceCriterion(
        criterion_id="crit_ro_01",
        description="Verify read-only behavior",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Read-only test", user_request="Do not mutate", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s_ro",
        collected_at="2026-09-24T12:00:00Z",
        verification_facts={"crit_ro_01": True},
    )

    evaluator.evaluate(goal, evidence)

    assert goal.status == GoalStatus.PENDING
    assert evidence.verification_facts == {"crit_ro_01": True}


def test_scenario_l_deterministic_semantic_result(evaluator):
    """L. Deterministic semantic result: identical outputs for identical inputs."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_det_01",
        description="Verify determinism",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Det test", user_request="Determinism", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s_det",
        collected_at="2026-09-24T12:00:00Z",
        verification_facts={"crit_det_01": True},
    )

    res1 = evaluator.evaluate(goal, evidence)
    res2 = evaluator.evaluate(goal, evidence)

    assert res1.goal_id == res2.goal_id
    assert res1.status == res2.status
    assert res1.evaluations == res2.evaluations
    assert res1.missing_requirements == res2.missing_requirements
    assert res1.recommended_action == res2.recommended_action


def test_scenario_m_empty_evidence(evaluator):
    """M. Empty evidence: conservative result UNKNOWN."""
    c1 = AcceptanceCriterion(
        criterion_id="crit_emp_01",
        description="File src/app.py exists",
        criteria_type=AcceptanceCriteriaType.EXPLICIT,
    )
    goal = Goal(statement="Empty ev test", user_request="Check app.py", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s_emp",
        collected_at="2026-09-24T12:00:00Z",
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.UNKNOWN
    assert result.recommended_action == RecommendedAction.WAIT_FOR_USER


def test_scenario_n_empty_criteria(evaluator):
    """N. Empty criteria: conservative result UNKNOWN."""
    goal = Goal(statement="Empty goal", user_request="No criteria defined", criteria=())
    evidence = EvidenceBundle(
        session_id="s_emp",
        collected_at="2026-09-24T12:00:00Z",
    )
    result = evaluator.evaluate(goal, evidence)
    assert result.status == GoalStatus.UNKNOWN
    assert result.recommended_action == RecommendedAction.WAIT_FOR_USER


def test_scenario_o_aggregation(evaluator):
    """O. Aggregation matrix test."""
    c_sat = AcceptanceCriterion(criterion_id="c_sat", description="Sat", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    c_unsat = AcceptanceCriterion(criterion_id="c_unsat", description="Unsat", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    c_unk = AcceptanceCriterion(criterion_id="c_unk", description="Unk", criteria_type=AcceptanceCriteriaType.EXPLICIT)

    ev_bundle = EvidenceBundle(
        session_id="s_agg",
        collected_at="2026-09-24T12:00:00Z",
        verification_facts={"c_sat": True, "c_unsat": False},
    )

    # 1. All satisfied -> FULFILLED
    g_all_sat = Goal(statement="G1", user_request="req", criteria=(c_sat,))
    r1 = evaluator.evaluate(g_all_sat, ev_bundle)
    assert r1.status == GoalStatus.FULFILLED
    assert r1.recommended_action == RecommendedAction.COMPLETE

    # 2. All unsatisfied -> UNFULFILLED
    g_all_unsat = Goal(statement="G2", user_request="req", criteria=(c_unsat,))
    r2 = evaluator.evaluate(g_all_unsat, ev_bundle)
    assert r2.status == GoalStatus.UNFULFILLED
    assert r2.recommended_action == RecommendedAction.REPLAN

    # 3. All unknown -> UNKNOWN
    g_all_unk = Goal(statement="G3", user_request="req", criteria=(c_unk,))
    r3 = evaluator.evaluate(g_all_unk, ev_bundle)
    assert r3.status == GoalStatus.UNKNOWN
    assert r3.recommended_action == RecommendedAction.WAIT_FOR_USER

    # 4. Mixed (satisfied + unsatisfied) -> PARTIALLY_FULFILLED (REPLAN)
    g_mix = Goal(statement="G4", user_request="req", criteria=(c_sat, c_unsat))
    r4 = evaluator.evaluate(g_mix, ev_bundle)
    assert r4.status == GoalStatus.PARTIALLY_FULFILLED
    assert r4.recommended_action == RecommendedAction.REPLAN

    # 5. Mixed (satisfied + unknown) -> PARTIALLY_FULFILLED (WAIT_FOR_USER)
    g_mix_unk = Goal(statement="G5", user_request="req", criteria=(c_sat, c_unk))
    r5 = evaluator.evaluate(g_mix_unk, ev_bundle)
    assert r5.status == GoalStatus.PARTIALLY_FULFILLED
    assert r5.recommended_action == RecommendedAction.WAIT_FOR_USER


def test_scenario_p_recommended_action_non_authoritative(evaluator):
    """P. Recommended action remains non-authoritative (no side-effects)."""
    c1 = AcceptanceCriterion(criterion_id="c_fail", description="Fail", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Non-auth test", user_request="req", criteria=(c1,))
    evidence = EvidenceBundle(
        session_id="s_na",
        collected_at="2026-09-24T12:00:00Z",
        verification_facts={"c_fail": False},
    )

    result = evaluator.evaluate(goal, evidence)

    assert result.status == GoalStatus.UNFULFILLED
    assert result.recommended_action == RecommendedAction.REPLAN
    assert isinstance(result.recommended_action, RecommendedAction)


# =====================================================================
# ADVERSARIAL POLARITY TESTS (A THROUGH J)
# =====================================================================

def test_adversarial_a_do_not_delete_exists(evaluator):
    """A. 'Do not delete X' + X exists -> SATISFIED."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_a", description="Do not delete src/main.py", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Preserve main", user_request="Do not delete src/main.py", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.SATISFIED


def test_adversarial_b_do_not_delete_absent(evaluator):
    """B. 'Do not delete X' + X absent -> UNKNOWN."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_b", description="Do not delete src/main.py", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Preserve main", user_request="Do not delete src/main.py", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=False)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.UNKNOWN


def test_adversarial_c_dont_delete_exists(evaluator):
    """C. 'Don't delete X' + X exists -> SATISFIED."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_c", description="Don't delete src/main.py", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Preserve main", user_request="Don't delete src/main.py", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.SATISFIED


def test_adversarial_d_do_not_remove_exists(evaluator):
    """D. 'Do not remove X' + X exists -> SATISFIED."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_d", description="Do not remove config.json", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Preserve config", user_request="Do not remove config.json", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"config.json": WorkspaceFact(path="config.json", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.SATISFIED


def test_adversarial_e_do_not_remove_absent(evaluator):
    """E. 'Do not remove X' + X absent -> UNKNOWN."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_e", description="Do not remove config.json", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Preserve config", user_request="Do not remove config.json", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"config.json": WorkspaceFact(path="config.json", exists=False)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.UNKNOWN


def test_adversarial_f_should_remain_exists(evaluator):
    """F. 'X should remain' + X exists -> SATISFIED."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_f", description="File README.md should remain", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Keep readme", user_request="README should remain", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"README.md": WorkspaceFact(path="README.md", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.SATISFIED


def test_adversarial_g_should_remain_absent(evaluator):
    """G. 'X should remain' + X absent -> UNKNOWN."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_g", description="File README.md should remain", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Keep readme", user_request="README should remain", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"README.md": WorkspaceFact(path="README.md", exists=False)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.UNKNOWN


def test_adversarial_h_do_not_modify_exists(evaluator):
    """H. 'Do not modify X' + X exists -> UNKNOWN."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_h", description="Do not modify ada/domain/goal.py", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Integrity check", user_request="Do not modify goal.py", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"ada/domain/goal.py": WorkspaceFact(path="ada/domain/goal.py", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.UNKNOWN


def test_adversarial_i_do_not_remove_ensure_exists(evaluator):
    """I. 'Do not remove X; ensure X exists' + X exists -> SATISFIED."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_i", description="Do not remove src/main.py; ensure src/main.py exists", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Ensure main", user_request="Preserve and ensure main.py", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.SATISFIED


def test_adversarial_j_ambiguous_conflicting_signals(evaluator):
    """J. Ambiguous conflicting signals -> UNKNOWN."""
    c1 = AcceptanceCriterion(criterion_id="c_adv_j", description="Do not remove src/main.py; delete src/main.py", criteria_type=AcceptanceCriteriaType.EXPLICIT)
    goal = Goal(statement="Conflicting intent", user_request="Conflicting statement", criteria=(c1,))
    evidence = EvidenceBundle(session_id="s1", collected_at="2026-09-24T12:00:00Z", workspace_facts={"src/main.py": WorkspaceFact(path="src/main.py", exists=True)})
    res = evaluator.evaluate(goal, evidence)
    assert res.evaluations[0].status == CriterionStatus.UNKNOWN
