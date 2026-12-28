"""
Tests for Phase 2.3 Governed Git Mutations (`stage`, `commit`, `checkout`, `create_branch`),
destructive command rejection, secret blocking, and ToolDispatcher approval enforcement.
"""

from __future__ import annotations

from pathlib import Path
import subprocess
import pytest

from ada.security.capabilities import Capability
from ada.security.git_policy import GitPolicyError, validate_git_command, validate_git_operation
from ada.security.permissions import Policy
from ada.security.policy_engine import PolicyEngine
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.bootstrap import build_canonical_tool_registry
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.execution.git import GitTool


def _init_git_repo(repo: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ada-test@local"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "ADA Test"], cwd=str(repo), check=True, capture_output=True)
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), check=True, capture_output=True)


def test_git_governed_stage_commit_and_checkout(tmp_path: Path):
    _init_git_repo(tmp_path)
    policy = Policy(workspace_root=tmp_path, capabilities=frozenset({Capability.USE_GIT}))
    tool = GitTool(tmp_path, policy)

    # Create and checkout a feature branch
    res_br = tool.execute("create_branch", name="feat/studio")
    assert res_br.returncode == 0
    res_co = tool.execute("checkout", name="feat/studio")
    assert res_co.returncode == 0
    assert tool.execute("branch").output == "feat/studio"

    # Stage and commit a normal workspace file
    (tmp_path / "hello.py").write_text("print('ok')\n", encoding="utf-8")
    res_stage = tool.execute("stage", paths=["hello.py"])
    assert res_stage.returncode == 0

    res_commit = tool.execute("commit", message="add hello.py")
    assert res_commit.returncode == 0
    assert "add hello.py" in tool.execute("log", limit=2).output


def test_git_blocks_secret_staging_and_destructive_ops(tmp_path: Path):
    _init_git_repo(tmp_path)
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    policy = Policy(workspace_root=tmp_path, capabilities=frozenset({Capability.USE_GIT}))
    tool = GitTool(tmp_path, policy)

    with pytest.raises(PermissionError):
        tool.execute("stage", paths=[".env"])

    for forbidden_op in ("push", "reset", "clean", "rebase"):
        with pytest.raises(GitPolicyError):
            validate_git_operation(forbidden_op)

    for dangerous_cmd in (
        "git reset --hard HEAD~1",
        "git push --force origin main",
        "git clean -fd",
        "git checkout -- .",
    ):
        with pytest.raises(GitPolicyError):
            validate_git_command(dangerous_cmd)


def test_dispatcher_enforces_approval_for_git_mutations(tmp_path: Path):
    _init_git_repo(tmp_path)
    (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")

    policy = Policy(workspace_root=tmp_path, capabilities=frozenset({Capability.USE_GIT, Capability.READ_FILES}))
    registry = build_canonical_tool_registry(workspace=tmp_path, policy=policy)
    approval_calls: list[str] = []

    def _approve(prompt: str) -> bool:
        approval_calls.append(prompt)
        return True

    # In CODE mode with PolicyEngine: mutating git op requires approval
    dispatcher_code = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=ApprovalManager(callback=_approve),
        audit=AuditLog(tmp_path / ".ada" / "audit.jsonl"),
        policy_engine=PolicyEngine(policy),
        active_mode="CODE",
    )
    obs = dispatcher_code.dispatch("git", {"operation": "stage", "paths": ["a.txt"]}, return_observation=True)
    assert obs.success is True
    assert len(approval_calls) >= 1

    # In ASK mode: mutating git op must be denied fail-closed
    dispatcher_ask = ToolDispatcher(
        registry=registry,
        policy=policy,
        approvals=ApprovalManager(callback=_approve),
        audit=AuditLog(tmp_path / ".ada" / "audit.jsonl"),
        policy_engine=PolicyEngine(policy),
        active_mode="ASK",
    )
    obs_ask = dispatcher_ask.dispatch("git", {"operation": "commit", "message": "should fail"}, return_observation=True)
    assert obs_ask.success is False
