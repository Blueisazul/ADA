"""
Unit and security tests for ADA 0.5-C Phase C1: Canonical Tool Definitions.
Validates:
1. ToolDefinition does NOT have category.
2. Tool.category legacy continues to exist.
3. input_schema protects nested dicts.
4. input_schema protects nested lists.
5. input_schema does not change if original object changes.
6. No heuristic translation legacy -> canonical exists.
7. is_mutating depends exclusively on effects.
8. The 9 canonical definitions exist.
9. Forbidden fields remain absent.
"""

import dataclasses
from dataclasses import FrozenInstanceError
import unittest

from ada.security.capabilities import Capability as LegacyCapability
from ada.tools.base import BaseTool, Tool, ToolCategory, ToolRequest, ToolResult
from ada.tools.definitions import (
    ALLOWED_EXECUTION_TYPES,
    CANONICAL_TOOL_DEFINITIONS,
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
    ToolEffect,
    ToolRisk,
    get_canonical_tool_definition,
)


class TestToolDefinitionsC1(unittest.TestCase):
    """Test suite verifying C1 Canonical Tool Contracts."""

    def test_01_tool_definition_has_no_category(self) -> None:
        """1. ToolDefinition does NOT have 'category' attribute or dataclass field."""
        fields = [f.name for f in dataclasses.fields(ToolDefinition)]
        self.assertNotIn("category", fields)

        defn = ToolDefinition(name="test_no_cat", description="desc")
        self.assertFalse(hasattr(defn, "category"))

        # Instantiating canonical ToolDefinition with category raises TypeError
        with self.assertRaises(TypeError):
            ToolDefinition(name="test_cat", description="desc", category="EXECUTION")  # type: ignore

    def test_02_legacy_tool_category_continues_to_exist(self) -> None:
        """2. Tool.category legacy attribute continues to exist on Tool instance."""
        tool = Tool("custom_tool", category=ToolCategory.EXECUTION)
        self.assertEqual(tool.category, ToolCategory.EXECUTION)
        # But its underlying canonical definition does not have category
        self.assertFalse(hasattr(tool.definition, "category"))

    def test_03_input_schema_protects_nested_dicts(self) -> None:
        """3. input_schema deeply protects nested dicts against mutation."""
        original = {
            "nested": {
                "key": "value",
            },
        }
        defn = ToolDefinition(
            name="test_nested_dict",
            description="desc",
            input_schema=original,
        )
        with self.assertRaises(TypeError):
            defn.input_schema["nested"]["key"] = "changed"  # type: ignore

    def test_04_input_schema_protects_nested_lists(self) -> None:
        """4. input_schema deeply protects nested lists/tuples against mutation."""
        original = {
            "items": [1, 2, 3],
        }
        defn = ToolDefinition(
            name="test_nested_list",
            description="desc",
            input_schema=original,
        )
        # Nested list was frozen to tuple
        self.assertIsInstance(defn.input_schema["items"], tuple)
        with self.assertRaises((TypeError, AttributeError)):
            defn.input_schema["items"].append(4)  # type: ignore
        with self.assertRaises(TypeError):
            defn.input_schema["items"][0] = 99  # type: ignore

    def test_05_input_schema_does_not_change_if_original_mutates(self) -> None:
        """5. input_schema does not change if original input object is mutated."""
        original = {
            "nested": {
                "key": "value"
            },
            "items": [1, 2]
        }

        definition = ToolDefinition(
            name="test",
            description="test",
            input_schema=original,
        )

        original["nested"]["key"] = "changed"
        original["items"].append(3)

        # La definición NO debe cambiar
        self.assertEqual(definition.input_schema["nested"]["key"], "value")
        self.assertEqual(definition.input_schema["items"], (1, 2))

        # Además, mutaciones directas deben fallar
        with self.assertRaises(TypeError):
            definition.input_schema["nested"]["key"] = "changed"  # type: ignore

        with self.assertRaises(AttributeError):
            definition.input_schema["items"].append(3)  # type: ignore

    def test_06_no_heuristic_translation_legacy_to_canonical(self) -> None:
        """6. No heuristic translation legacy -> canonical exists in Tool.__init__."""
        # Test all legacy heuristic keywords: read, write, command, exec, git, network, web
        legacy_heuristic_keywords = [
            ("legacy_read_tool", "read", True),
            ("legacy_write_tool", "write", True),
            ("legacy_command_tool", "command", False),
            ("legacy_exec_tool", "exec", True),
            ("legacy_git_tool", "git", False),
            ("legacy_network_tool", "network", True),
            ("legacy_web_tool", "web", False),
            ("custom_tool_1", LegacyCapability.READ_FILES, True),
            ("custom_tool_2", LegacyCapability.WRITE_FILES, False),
        ]

        for name, cap, req_app in legacy_heuristic_keywords:
            tool = Tool(
                name,
                description="desc",
                capability=cap,
                requires_approval=req_app,
            )
            # Legacy attributes are strictly preserved
            self.assertEqual(tool.capability, cap)
            self.assertEqual(tool.requires_approval, req_app)

            # Canonical ToolDefinition has default values, NOT heuristically inferred values
            self.assertEqual(tool.definition.name, name)
            self.assertEqual(tool.definition.capabilities, frozenset())
            self.assertEqual(tool.definition.effects, frozenset())
            self.assertEqual(tool.definition.risk, ToolRisk.LOW)
            self.assertEqual(tool.definition.approval, ToolApprovalRequirement.NEVER)
            self.assertFalse(tool.definition.is_mutating)

    def test_07_is_mutating_depends_exclusively_on_effects(self) -> None:
        """7. is_mutating depends exclusively on effects (WORKSPACE_MODIFY or WORKSPACE_DELETE)."""
        read_def = ToolDefinition(name="t", description="d", effects=frozenset({ToolEffect.NONE}))
        self.assertFalse(read_def.is_mutating)

        mod_def = ToolDefinition(name="t", description="d", effects=frozenset({ToolEffect.WORKSPACE_MODIFY}))
        self.assertTrue(mod_def.is_mutating)

        del_def = ToolDefinition(name="t", description="d", effects=frozenset({ToolEffect.WORKSPACE_DELETE}))
        self.assertTrue(del_def.is_mutating)

        sys_def = ToolDefinition(name="t", description="d", effects=frozenset({ToolEffect.SYSTEM_EXECUTE}))
        self.assertFalse(sys_def.is_mutating)

        net_def = ToolDefinition(name="t", description="d", effects=frozenset({ToolEffect.NETWORK_TRANSMIT}))
        self.assertFalse(net_def.is_mutating)

        vcs_def = ToolDefinition(name="t", description="d", effects=frozenset({ToolEffect.VCS_STATE_CHANGE}))
        self.assertFalse(vcs_def.is_mutating)

    def test_08_canonical_nine_tools_definitions_exist(self) -> None:
        """8. All 9 canonical tool definitions exist in CANONICAL_TOOL_DEFINITIONS."""
        expected_nine = {
            "read_files",
            "list_files",
            "search",
            "apply_patch",
            "shell",
            "run_tests",
            "git",
            "fetch_web",
            "search_web",
        }
        self.assertEqual(set(CANONICAL_TOOL_DEFINITIONS.keys()), expected_nine)

        for name in expected_nine:
            defn = get_canonical_tool_definition(name)
            self.assertIsNotNone(defn)
            self.assertEqual(defn.name, name)
            self.assertIsInstance(defn.capabilities, frozenset)
            self.assertIsInstance(defn.effects, frozenset)
            self.assertIsInstance(defn.runtime_requirements, RuntimeRequirements)

        # Tool instantiation of canonical name connects directly to canonical definition
        prod_tool = Tool("apply_patch")
        self.assertIs(prod_tool.definition, CANONICAL_TOOL_DEFINITIONS["apply_patch"])
        self.assertTrue(prod_tool.is_mutating)

    def test_09_forbidden_fields_remain_absent(self) -> None:
        """9. Forbidden fields remain absent from ToolDefinition."""
        fields = [f.name for f in dataclasses.fields(ToolDefinition)]
        forbidden = [
            "category",
            "output_schema",
            "permission",
            "authorization",
            "mode",
            "session",
            "plan",
            "approval_state",
            "handler",
            "runtime_instance",
        ]
        for f in forbidden:
            self.assertNotIn(f, fields)

        # Confirm exactly the 9 approved canonical fields
        expected_fields = [
            "name",
            "description",
            "input_schema",
            "capabilities",
            "effects",
            "risk",
            "approval",
            "runtime_requirements",
            "tags",
        ]
        self.assertEqual(fields, expected_fields)


if __name__ == "__main__":
    unittest.main()
