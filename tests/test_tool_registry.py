"""
Unit and security tests for ADA 0.5-C Phase C2: Canonical Tool Registry.
Validates:
1. canonical registration
2. handler None rejection
3. non-callable handler accepted
4. name identity invariant
5. uppercase rejected
6. whitespace rejected
7. internal whitespace rejected
8. special characters rejected
9. duplicate registration rejected
10. freeze locks registration
11. freeze idempotent
12. reads work after freeze
13. unknown definition
14. unknown handler
15. has semantics
16. deterministic list
17. new list isolation
18. legacy registration
19. BaseTool identity preservation
20. canonical-only get raises
21. definition immutability
22. handler never invoked during register/lookup
23. instance isolation
24. list_tools compatibility
25. definitions compatibility
"""

import unittest
from typing import Any, Dict

from ada.tools.base import BaseTool, Tool, ToolCategory, ToolRequest, ToolResult
from ada.tools.definitions import (
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
    ToolEffect,
    ToolRisk,
)
from ada.tools.registry import (
    DuplicateToolError,
    InvalidToolNameError,
    RegistryFrozenError,
    ToolRegistry,
    UnknownToolError,
    _validate_tool_name,
)


class TestToolRegistryC2(unittest.TestCase):
    """Exhaustive test suite for C2 Canonical Tool Registry."""

    def setUp(self) -> None:
        self.registry = ToolRegistry()

    def _create_sample_definition(self, name: str = "sample_tool") -> ToolDefinition:
        return ToolDefinition(
            name=name,
            description=f"Description for {name}",
            input_schema={"type": "object", "properties": {"q": {"type": "string"}}},
            capabilities=frozenset({ToolCapability.FS_READ}),
            effects=frozenset({ToolEffect.NONE}),
            risk=ToolRisk.LOW,
            approval=ToolApprovalRequirement.NEVER,
            runtime_requirements=RuntimeRequirements(
                execution_type="in_process",
                requires_network=False,
                requires_workspace_write=False,
                timeout_seconds=10.0,
            ),
            tags=frozenset({"test"}),
        )

    def test_01_canonical_registration(self) -> None:
        """1. Successful registration of ToolDefinition and handler."""
        defn = self._create_sample_definition("my_reader")
        dummy_handler = lambda q: f"result: {q}"

        self.registry.register(defn, dummy_handler)

        self.assertTrue(self.registry.has("my_reader"))
        self.assertIs(self.registry.get_definition("my_reader"), defn)
        self.assertIs(self.registry.get_handler("my_reader"), dummy_handler)

    def test_02_handler_none_rejection(self) -> None:
        """2. Registering with handler=None in canonical mode raises ValueError."""
        defn = self._create_sample_definition("no_handler_tool")
        with self.assertRaises(ValueError):
            self.registry.register(defn, None)

    def test_03_non_callable_handler_accepted(self) -> None:
        """3. Registering an opaque non-callable object as handler is accepted."""
        defn = self._create_sample_definition("opaque_handler_tool")
        opaque_handler = {"type": "rpc_spec", "endpoint": "http://localhost:9000"}

        self.registry.register(defn, opaque_handler)
        self.assertIs(self.registry.get_handler("opaque_handler_tool"), opaque_handler)

    def test_04_name_identity_invariant(self) -> None:
        """4. definition.name == registry key invariant is strictly maintained."""
        defn = self._create_sample_definition("canonical.name.1")
        self.registry.register(defn, "handler_1")

        self.assertEqual(defn.name, "canonical.name.1")
        self.assertIn("canonical.name.1", self.registry._definitions)
        self.assertEqual(list(self.registry._definitions.keys())[0], defn.name)

    def test_05_uppercase_rejected(self) -> None:
        """5. Names containing uppercase letters are strictly rejected."""
        defn = self._create_sample_definition("valid_name")
        object.__setattr__(defn, "name", "MyTool")

        with self.assertRaises(InvalidToolNameError):
            self.registry.register(defn, "handler")

        with self.assertRaises(InvalidToolNameError):
            _validate_tool_name("Read_Files")

    def test_06_whitespace_rejected(self) -> None:
        """6. Names with leading/trailing whitespace are strictly rejected during register."""
        defn = self._create_sample_definition("valid_name")
        object.__setattr__(defn, "name", " my_tool ")

        with self.assertRaises(InvalidToolNameError):
            self.registry.register(defn, "handler")

        with self.assertRaises(InvalidToolNameError):
            _validate_tool_name("  read_files")

    def test_07_internal_whitespace_rejected(self) -> None:
        """7. Names with internal spaces are strictly rejected."""
        defn = self._create_sample_definition("valid_name")
        object.__setattr__(defn, "name", "my tool")

        with self.assertRaises(InvalidToolNameError):
            self.registry.register(defn, "handler")

        with self.assertRaises(InvalidToolNameError):
            _validate_tool_name("read files")

    def test_08_special_characters_rejected(self) -> None:
        """8. Names with forbidden special characters (-, $, /, etc.) are rejected."""
        for invalid_name in ["tool-name", "tool$name", "tool/name", "tool@name", "", "tool!"]:
            defn = self._create_sample_definition("valid_name")
            object.__setattr__(defn, "name", invalid_name)

            with self.assertRaises(InvalidToolNameError):
                self.registry.register(defn, "handler")

            with self.assertRaises(InvalidToolNameError):
                _validate_tool_name(invalid_name)

    def test_09_duplicate_registration_rejected(self) -> None:
        """9. Duplicate tool registrations are rejected fail-closed."""
        defn1 = self._create_sample_definition("dup_tool")
        defn2 = self._create_sample_definition("dup_tool")

        self.registry.register(defn1, "handler_1")
        with self.assertRaises(DuplicateToolError):
            self.registry.register(defn2, "handler_2")

        # Original registration remains intact
        self.assertIs(self.registry.get_handler("dup_tool"), "handler_1")

    def test_10_freeze_locks_registration(self) -> None:
        """10. freeze() irreversibly prevents subsequent registrations."""
        defn1 = self._create_sample_definition("tool_before_freeze")
        defn2 = self._create_sample_definition("tool_after_freeze")

        self.registry.register(defn1, "handler_1")
        self.assertFalse(self.registry.is_frozen)

        self.registry.freeze()
        self.assertTrue(self.registry.is_frozen)

        with self.assertRaises(RegistryFrozenError):
            self.registry.register(defn2, "handler_2")

        self.assertFalse(self.registry.has("tool_after_freeze"))

    def test_11_freeze_idempotent(self) -> None:
        """11. freeze() can be called multiple times without error."""
        self.registry.freeze()
        self.registry.freeze()
        self.registry.freeze()
        self.assertTrue(self.registry.is_frozen)

    def test_12_reads_work_after_freeze(self) -> None:
        """12. All read/lookup operations continue to work normally after freeze()."""
        defn = self._create_sample_definition("frozen_readable")
        self.registry.register(defn, "handler_read")
        self.registry.freeze()

        self.assertTrue(self.registry.has("frozen_readable"))
        self.assertIs(self.registry.get_definition("frozen_readable"), defn)
        self.assertEqual(self.registry.get_handler("frozen_readable"), "handler_read")
        self.assertEqual(len(self.registry.list_definitions()), 1)

    def test_13_unknown_definition(self) -> None:
        """13. get_definition() raises UnknownToolError for unregistered tools."""
        with self.assertRaises(UnknownToolError):
            self.registry.get_definition("non_existent_tool")

        with self.assertRaises(UnknownToolError):
            self.registry.get_definition("")

    def test_14_unknown_handler(self) -> None:
        """14. get_handler() raises UnknownToolError for unregistered tools."""
        with self.assertRaises(UnknownToolError):
            self.registry.get_handler("non_existent_tool")

        with self.assertRaises(UnknownToolError):
            self.registry.get_handler("")

    def test_15_has_semantics(self) -> None:
        """15. has() fail-closed semantics for unknown, empty, None, or invalid names."""
        defn = self._create_sample_definition("exists_tool")
        self.registry.register(defn, "handler")

        self.assertTrue(self.registry.has("exists_tool"))
        self.assertTrue(self.registry.has("EXISTS_TOOL"))  # Normalized lookup
        self.assertFalse(self.registry.has("not_exists"))
        self.assertFalse(self.registry.has(""))
        self.assertFalse(self.registry.has("   "))
        self.assertFalse(self.registry.has(None))  # type: ignore
        self.assertFalse(self.registry.has("invalid$name"))

    def test_16_deterministic_list(self) -> None:
        """16. list_definitions() returns items sorted lexicographically by definition.name."""
        names = ["z_tool", "a_tool", "m_tool", "b_tool", "c.sub_tool"]
        for n in names:
            self.registry.register(self._create_sample_definition(n), f"handler_{n}")

        sorted_names = [d.name for d in self.registry.list_definitions()]
        expected_names = sorted(names)
        self.assertEqual(sorted_names, expected_names)

    def test_17_new_list_isolation(self) -> None:
        """17. list_definitions() returns a new list; modifying it does not corrupt registry."""
        defn = self._create_sample_definition("isolated_tool")
        self.registry.register(defn, "handler")

        defs_list = self.registry.list_definitions()
        self.assertEqual(len(defs_list), 1)

        defs_list.append("corrupted_entry")  # type: ignore
        self.assertEqual(len(self.registry.list_definitions()), 1)

    def test_18_legacy_registration(self) -> None:
        """18. register(BaseTool) registers into _legacy_tools, _definitions, and _handlers."""
        tool = Tool(
            "legacy_reader",
            description="Legacy reader tool",
            input_schema={"type": "object"},
            executor=lambda: "executed",
            category=ToolCategory.READ_ONLY,
        )

        self.registry.register(tool)

        self.assertTrue(self.registry.has("legacy_reader"))
        self.assertIs(self.registry.get_definition("legacy_reader"), tool.definition)
        self.assertIsNotNone(self.registry.get_handler("legacy_reader"))
        self.assertIn("legacy_reader", self.registry._legacy_tools)

    def test_19_basetool_identity_preservation(self) -> None:
        """19. get(name) returns exactly the original BaseTool instance."""
        tool = Tool("original_tool", description="desc", category=ToolCategory.EXECUTION)
        self.registry.register(tool)

        resolved_tool = self.registry.get("original_tool")
        self.assertIs(resolved_tool, tool)

    def test_20_canonical_only_get_raises(self) -> None:
        """20. get(name) raises UnknownToolError for tools registered only via canonical API."""
        defn = self._create_sample_definition("canonical_only_tool")
        self.registry.register(defn, "canonical_handler")

        # Canonical lookup succeeds
        self.assertIs(self.registry.get_definition("canonical_only_tool"), defn)
        self.assertEqual(self.registry.get_handler("canonical_only_tool"), "canonical_handler")

        # Legacy get() fails closed without fabricating an artificial BaseTool
        with self.assertRaises(UnknownToolError):
            self.registry.get("canonical_only_tool")

    def test_21_definition_immutability(self) -> None:
        """21. ToolDefinition is not modified in any way by the Registry."""
        defn = self._create_sample_definition("immutable_check")
        caps_before = defn.capabilities
        effects_before = defn.effects
        risk_before = defn.risk

        self.registry.register(defn, "handler")

        registered_defn = self.registry.get_definition("immutable_check")
        self.assertEqual(registered_defn.capabilities, caps_before)
        self.assertEqual(registered_defn.effects, effects_before)
        self.assertEqual(registered_defn.risk, risk_before)

    def test_22_handler_never_invoked_during_register_or_lookup(self) -> None:
        """22. Registry never executes or invokes the handler during register or lookup."""
        invoked = False

        def bad_handler():
            nonlocal invoked
            invoked = True
            raise RuntimeError("Should never be called by registry")

        defn = self._create_sample_definition("unexecuted_handler_tool")
        self.registry.register(defn, bad_handler)
        _ = self.registry.get_handler("unexecuted_handler_tool")
        _ = self.registry.has("unexecuted_handler_tool")
        _ = self.registry.list_definitions()

        self.assertFalse(invoked)

    def test_23_instance_isolation(self) -> None:
        """23. Multiple ToolRegistry instances do not share state or freeze status."""
        reg1 = ToolRegistry()
        reg2 = ToolRegistry()

        defn = self._create_sample_definition("tool_in_reg1")
        reg1.register(defn, "handler1")
        reg1.freeze()

        self.assertTrue(reg1.has("tool_in_reg1"))
        self.assertTrue(reg1.is_frozen)

        self.assertFalse(reg2.has("tool_in_reg1"))
        self.assertFalse(reg2.is_frozen)

    def test_24_list_tools_compatibility(self) -> None:
        """24. list_tools() legacy alias returns the same definitions as list_definitions()."""
        tool1 = Tool("alpha_tool", description="desc")
        tool2 = Tool("beta_tool", description="desc")
        self.registry.register(tool1)
        self.registry.register(tool2)

        self.assertEqual(self.registry.list_tools(), self.registry.list_definitions())

    def test_25_definitions_compatibility(self) -> None:
        """25. definitions() returns serialized dicts expected by ToolDispatcher."""
        tool = Tool("dict_tool", description="A tool for dict test")
        self.registry.register(tool)

        defs = self.registry.definitions()
        self.assertIsInstance(defs, list)
        self.assertEqual(len(defs), 1)
        self.assertIsInstance(defs[0], dict)
        self.assertEqual(defs[0]["name"], "dict_tool")
        self.assertEqual(defs[0]["description"], "A tool for dict test")


if __name__ == "__main__":
    unittest.main()
