from pathlib import Path
import sys
import tempfile
import unittest
from typing import Any, Dict
from unittest.mock import MagicMock

from ada.checkpoint.manager import CheckpointManager
from ada.security.capabilities import Capability
from ada.security.modes import Capability as ModeCapability
from ada.security.permissions import Policy
from ada.security.policy_engine import PolicyEngine
from ada.tools.approvals import ApprovalManager
from ada.tools.audit import AuditLog
from ada.tools.definitions import (
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
    ToolEffect,
    ToolRisk,
)
from ada.tools.dispatcher import ToolDispatcher
from ada.tools.registry import ToolRegistry, UnknownToolError
from ada.tools.validation import ToolInputError


class TestToolDispatcherCanonicalC4(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        self.audit_file = self.workspace / "audit.jsonl"
        self.audit = AuditLog(self.audit_file)
        self.policy = Policy(workspace_root=self.workspace, auto_approve=False)
        self.approvals = ApprovalManager(callback=lambda _: True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_canonical_tool(
        self,
        name: str = "sample_tool",
        is_mutating: bool = False,
        handler: Any = None,
    ) -> tuple[ToolDefinition, Any]:
        effects = frozenset({ToolEffect.WORKSPACE_MODIFY}) if is_mutating else frozenset({ToolEffect.NONE})
        caps = frozenset({ToolCapability.FS_WRITE}) if is_mutating else frozenset({ToolCapability.FS_READ})
        schema = {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path"],
        }
        defn = ToolDefinition(
            name=name,
            description=f"Sample tool {name}",
            input_schema=schema,
            capabilities=caps,
            effects=effects,
            risk=ToolRisk.LOW,
            approval=ToolApprovalRequirement.NEVER,
            runtime_requirements=RuntimeRequirements(),
            tags=frozenset({"sample"}),
        )
        if handler is None:
            def _dummy_handler(**kwargs: Any) -> Dict[str, Any]:
                return {"status": "ok", "received": kwargs}
            handler = _dummy_handler
        return defn, handler

    def test_01_dispatch_uses_get_definition_and_get_handler_directly(self) -> None:
        """1. dispatch() directly queries get_definition() and get_handler()."""
        registry = ToolRegistry()
        defn, handler = self._create_canonical_tool("read_test")
        registry.register(defn, handler)

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
        )

        orig_get_def = registry.get_definition
        orig_get_hdl = registry.get_handler

        get_def_calls = []
        get_hdl_calls = []

        def spy_get_def(name: str) -> ToolDefinition:
            get_def_calls.append(name)
            return orig_get_def(name)

        def spy_get_hdl(name: str) -> Any:
            get_hdl_calls.append(name)
            return orig_get_hdl(name)

        registry.get_definition = spy_get_def
        registry.get_handler = spy_get_hdl

        res = dispatcher.dispatch("read_test", {"path": "file.txt"})
        self.assertEqual(res["status"], "ok")
        self.assertIn("read_test", get_def_calls)
        self.assertIn("read_test", get_hdl_calls)

    def test_02_registry_get_is_not_called_during_canonical_dispatch(self) -> None:
        """2. Overwriting registry.get to raise an exception proves dispatch does not depend on BaseTool lookup."""
        registry = ToolRegistry()
        defn, handler = self._create_canonical_tool("no_legacy_get")
        registry.register(defn, handler)

        def poison_get(name: str) -> Any:
            raise AssertionError("registry.get() was unexpectedly called in canonical dispatch!")

        registry.get = poison_get

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
        )

        res = dispatcher.dispatch("no_legacy_get", {"path": "file.txt"})
        self.assertEqual(res["status"], "ok")

    def test_03_input_validation_uses_definition_argument_schema(self) -> None:
        """3. Input validation validates arguments against definition.argument_schema and raises ToolInputError."""
        registry = ToolRegistry()
        defn, handler = self._create_canonical_tool("validate_test")
        registry.register(defn, handler)

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
        )

        # Missing required parameter "path"
        with self.assertRaises(ToolInputError):
            dispatcher.dispatch("validate_test", {"content": "orphan content"})

        # Invalid type for "path"
        with self.assertRaises(ToolInputError):
            dispatcher.dispatch("validate_test", {"path": 12345})

    def test_04_canonical_mutation_detection_uses_definition_is_mutating(self) -> None:
        """4. definition.is_mutating=True triggers checkpoint prepare; is_mutating=False does not."""
        registry = ToolRegistry()
        mut_def, mut_hdl = self._create_canonical_tool("mut_tool", is_mutating=True)
        ro_def, ro_hdl = self._create_canonical_tool("ro_tool", is_mutating=False)
        registry.register(mut_def, mut_hdl)
        registry.register(ro_def, ro_hdl)

        mock_cp = MagicMock()
        mock_cp.prepare_mutation.return_value = MagicMock(success=True)

        mut_policy = Policy(
            workspace_root=self.workspace,
            capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES}),
            auto_approve=True,
        )
        dispatcher = ToolDispatcher(
            registry=registry,
            policy=mut_policy,
            approvals=self.approvals,
            audit=self.audit,
            checkpoint_manager=mock_cp,
        )

        # Read-only tool dispatch: checkpoint NOT prepared
        dispatcher.dispatch("ro_tool", {"path": "ro.txt"})
        mock_cp.prepare_mutation.assert_not_called()

        # Mutating tool dispatch: checkpoint WAS prepared
        dispatcher.dispatch("mut_tool", {"path": "mut.txt"})
        mock_cp.prepare_mutation.assert_called_once_with(path="mut.txt")

    def test_05_unknown_tool_fails_closed_without_policy_or_approval(self) -> None:
        """5. Unknown tool name raises UnknownToolError and does not query PolicyEngine or ApprovalManager."""
        registry = ToolRegistry()
        mock_pe = MagicMock()
        mock_approvals = MagicMock()

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=mock_approvals,
            audit=self.audit,
            policy_engine=mock_pe,
        )

        with self.assertRaises(UnknownToolError):
            dispatcher.dispatch("completely_unknown_tool_xyz", {"arg": "val"})

        # Assert zero policy evaluation and zero approval calls
        mock_pe.evaluate.assert_not_called()
        mock_approvals.request.assert_not_called()

        # Check that audit log recorded "unknown tool"
        audit_content = self.audit_file.read_text(encoding="utf-8")
        self.assertIn("unknown tool", audit_content)

    def test_06_canonical_only_registry_works_without_basetool(self) -> None:
        """6. A ToolRegistry with pure ToolDefinition + handler (no BaseTool registered) works flawlessly."""
        registry = ToolRegistry()
        defn, handler = self._create_canonical_tool("pure_canonical")
        registry.register(defn, handler)

        self.assertEqual(len(registry._legacy_tools), 0)
        with self.assertRaises(UnknownToolError):
            registry.get("pure_canonical")

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
        )

        res = dispatcher.dispatch("pure_canonical", {"path": "test.txt"})
        self.assertEqual(res["status"], "ok")

    def test_07_policy_engine_authorization_remains_intact(self) -> None:
        """7. PolicyEngine maintains authority: ASK mode denies mutation, CODE mode requests approval."""
        registry = ToolRegistry()
        defn, handler = self._create_canonical_tool("apply_patch", is_mutating=True)
        registry.register(defn, handler)

        engine = PolicyEngine(self.policy)

        # In ASK mode: apply_patch is denied by PolicyEngine
        dispatcher_ask = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
            policy_engine=engine,
            active_mode="ASK",
        )
        with self.assertRaises(PermissionError) as cm:
            dispatcher_ask.dispatch("apply_patch", {"path": "a.py", "content": "print(1)"})
        self.assertIn("denied by PolicyEngine in mode 'ASK'", str(cm.exception))

        # In CODE mode with host approval rejected: denied
        rejecting_approvals = ApprovalManager(callback=lambda _: False)
        dispatcher_code = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=rejecting_approvals,
            audit=self.audit,
            policy_engine=engine,
            active_mode="CODE",
        )
        with self.assertRaises(PermissionError) as cm:
            dispatcher_code.dispatch("apply_patch", {"path": "a.py", "content": "print(1)"})
        self.assertIn("User rejected approval", str(cm.exception))

    def test_08_checkpoint_behavior_remains_intact(self) -> None:
        """8. Mutating tool performs prepare_mutation -> handler execution -> record_post_mutation."""
        target_file = self.workspace / "sample.txt"
        target_file.write_text("initial", encoding="utf-8")

        def _patch_handler(path: str, content: str) -> Dict[str, Any]:
            p = self.workspace / path
            p.write_text(content, encoding="utf-8")
            return {"patched": path}

        defn, handler = self._create_canonical_tool("apply_patch", is_mutating=True, handler=_patch_handler)
        registry = ToolRegistry()
        registry.register(defn, handler)

        cp_mgr = CheckpointManager(self.workspace)
        cp_res = cp_mgr.create_checkpoint(session_id="s1", step_id="step1")
        self.assertTrue(cp_res.success)

        mut_policy = Policy(
            workspace_root=self.workspace,
            capabilities=frozenset({Capability.READ_FILES, Capability.WRITE_FILES}),
            auto_approve=True,
        )
        dispatcher = ToolDispatcher(
            registry=registry,
            policy=mut_policy,
            approvals=self.approvals,
            audit=self.audit,
            checkpoint_manager=cp_mgr,
        )

        res = dispatcher.dispatch("apply_patch", {"path": "sample.txt", "content": "modified"})
        self.assertEqual(res["patched"], "sample.txt")
        self.assertEqual(target_file.read_text(encoding="utf-8"), "modified")

        # Confirm rollback restores pre-mutation state
        rollback_res = cp_mgr.rollback(cp_res.checkpoint_id)
        self.assertTrue(rollback_res.success)
        self.assertEqual(target_file.read_text(encoding="utf-8"), "initial")

    def test_09_canonical_dispatch_does_not_depend_on_bootstrap(self) -> None:
        """9. ada.tools.dispatcher does not import ada.tools.bootstrap."""
        import ada.tools.dispatcher as disp_mod
        # Inspect module globals and imported modules
        for name, val in vars(disp_mod).items():
            mod_str = str(getattr(val, "__module__", ""))
            self.assertNotIn(
                "ada.tools.bootstrap",
                mod_str,
                f"Dispatcher illegally imports from bootstrap: {name} ({mod_str})"
            )

    def test_10_canonical_handlers_are_invoked_directly_with_kwargs(self) -> None:
        """10. Canonical handler receives unpacked **arguments directly without ToolRequest wrapper."""
        received_args = {}

        def direct_handler(path: str, content: str = "default") -> Dict[str, Any]:
            received_args["path"] = path
            received_args["content"] = content
            return {"status": "ok"}

        defn, _ = self._create_canonical_tool("direct_tool")
        registry = ToolRegistry()
        registry.register(defn, direct_handler)

        dispatcher = ToolDispatcher(
            registry=registry,
            policy=self.policy,
            approvals=self.approvals,
            audit=self.audit,
        )

        dispatcher.dispatch("direct_tool", {"path": "foo.txt", "content": "bar"})
        self.assertEqual(received_args, {"path": "foo.txt", "content": "bar"})


if __name__ == "__main__":
    unittest.main()
