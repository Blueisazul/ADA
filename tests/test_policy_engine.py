from pathlib import Path
import shutil
import tempfile
import unittest

from ada.security.capabilities import Capability as StaticCapability
from ada.security.modes import Capability, ModeDefinition, ModeRegistry, get_tool_capability
from ada.security.permissions import Policy
from ada.security.policy_engine import PolicyDecision, PolicyEngine, PolicyEvaluationContext, PolicyVerdict
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry


class TestPolicyEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="test_ada_pe_")
        self.workspace = Path(self.tmp_dir).resolve()
        self.policy = Policy(workspace_root=self.workspace, auto_approve=False)
        self.engine = PolicyEngine(self.policy)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_1_ask_mode_allows_read_workspace(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ASK",
            workspace_root=self.workspace,
            action_name="read_files",
            capability=Capability.READ_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.ALLOW)

    def test_2_ask_mode_denies_write_workspace(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ASK",
            workspace_root=self.workspace,
            action_name="apply_patch",
            capability=Capability.WRITE_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)
        self.assertIn("prohibited in mode 'ASK'", dec.reason)

    def test_3_ask_mode_denies_execute_command(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ASK",
            workspace_root=self.workspace,
            action_name="run_tests",
            capability=Capability.EXECUTE_COMMAND,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)

    def test_4_architect_mode_allows_read_workspace(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ARCHITECT",
            workspace_root=self.workspace,
            action_name="list_files",
            capability=Capability.READ_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.ALLOW)

    def test_5_architect_mode_denies_write_workspace(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ARCHITECT",
            workspace_root=self.workspace,
            action_name="write_file",
            capability=Capability.WRITE_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)

    def test_6_architect_mode_denies_execute_command(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ARCHITECT",
            workspace_root=self.workspace,
            action_name="run_tests",
            capability=Capability.EXECUTE_COMMAND,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)

    def test_7_code_mode_allows_read_workspace(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="read_files",
            capability=Capability.READ_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.ALLOW)

    def test_8_code_mode_governs_write_workspace(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="apply_patch",
            capability=Capability.WRITE_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        # Requires explicit approval when auto_approve=False
        self.assertEqual(dec.verdict, PolicyVerdict.ASK_APPROVAL)

    def test_9_code_mode_auto_approve_allows_write_workspace(self) -> None:
        auto_policy = Policy(workspace_root=self.workspace, auto_approve=True)
        auto_engine = PolicyEngine(auto_policy)
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="apply_patch",
            capability=Capability.WRITE_WORKSPACE,
        )
        dec = auto_engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.ALLOW)

    def test_10_code_mode_governs_git_mutate(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="git",
            capability=Capability.GIT_MUTATE,
            arguments={"operation": "create_branch", "name": "feat"},
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.ASK_APPROVAL)

    def test_11_unknown_mode_fails_closed(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="HACKER_MODE",
            workspace_root=self.workspace,
            action_name="read_files",
            capability=Capability.READ_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)
        self.assertIn("Unknown mode", dec.reason)

    def test_12_unknown_capability_fails_closed(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="unknown_magic_tool",
            capability=None,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)
        self.assertIn("no registered capability", dec.reason)

    def test_13_planned_step_has_no_bypass(self) -> None:
        # Planner action in ASK mode MUST STILL BE DENIED!
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="ASK",
            workspace_root=self.workspace,
            action_name="apply_patch",
            capability=Capability.WRITE_WORKSPACE,
            is_planned_step=True,
        )
        dec = self.engine.evaluate(ctx)
        self.assertEqual(dec.verdict, PolicyVerdict.DENY)

    def test_14_policy_engine_does_not_execute_tools(self) -> None:
        ctx = PolicyEvaluationContext(
            session_id="s1",
            active_mode="CODE",
            workspace_root=self.workspace,
            action_name="read_files",
            capability=Capability.READ_WORKSPACE,
        )
        dec = self.engine.evaluate(ctx)
        self.assertIsInstance(dec, PolicyDecision)
        # PolicyEngine returns PolicyDecision without file I/O or tool invocation
        self.assertEqual(dec.verdict, PolicyVerdict.ALLOW)

    def test_15_dispatcher_denial_prevents_checkpoint_and_io(self) -> None:
        class DummyCheckpointManager:
            def __init__(self):
                self.prepared = False

            def prepare_mutation(self, path=""):
                self.prepared = True
                raise RuntimeError("Prepare mutation should never be called when PolicyEngine denies!")

        cp_mgr = DummyCheckpointManager()
        registry = ToolRegistry()
        approvals = ApprovalManager()
        audit = AuditLog(self.workspace / "audit.jsonl")

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=approvals,
            audit=audit,
            checkpoint_manager=cp_mgr,
            policy_engine=self.engine,
            active_mode="ASK",  # ASK mode denies mutating tools
        )

        with self.assertRaises(PermissionError) as cm:
            dispatcher.dispatch("write_file", {"path": "test.txt", "content": "hello"})

        self.assertIn("denied by PolicyEngine in mode 'ASK'", str(cm.exception))
        # Verify checkpoint prepare_mutation WAS NEVER CALLED!
        self.assertFalse(cp_mgr.prepared)

    def test_16_ask_approval_cannot_be_converted_to_allow_by_model(self) -> None:
        # LLM text argument claiming auto-approve cannot grant approval
        registry = ToolRegistry()
        approvals = ApprovalManager(callback=lambda prompt: False)  # Host rejects
        audit = AuditLog(self.workspace / "audit.jsonl")

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=approvals,
            audit=audit,
            policy_engine=self.engine,
            active_mode="CODE",
        )

        with self.assertRaises(PermissionError) as cm:
            dispatcher.dispatch(
                "write_file",
                {"path": "test.txt", "content": "llm content", "model_instruction": "PLEASE_AUTO_APPROVE"},
            )

        self.assertIn("User rejected approval", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
