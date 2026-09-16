"""
Unit and integration tests for ADA 0.5-C Phase C3: Canonical Tool Bootstrap.
Validates:
1. all 9 production tools registered
2. registry frozen after bootstrap
3. canonical definition identity preserved
4. legacy metadata cannot diverge from canonical
5. handlers are callable and wired
6. legacy get returns original BaseTool
7. bootstrap requires valid environment parameters
8. post-freeze mutation rejected
9. application uses bootstrap registry
10. legacy capability projection is deterministic
"""

from pathlib import Path
import tempfile
import unittest

from ada.security.capabilities import Capability
from ada.security.network_policy import NetworkPolicy
from ada.security.permissions import Policy
from ada.tools.base import BaseTool, Tool
from ada.tools.bootstrap import (
    CANONICAL_TO_LEGACY_CAPABILITY_MAP,
    build_canonical_tool_registry,
    derive_legacy_capability,
)
from ada.tools.definitions import (
    CANONICAL_TOOL_DEFINITIONS,
    RuntimeRequirements,
    ToolApprovalRequirement,
    ToolCapability,
    ToolDefinition,
    ToolEffect,
    ToolRisk,
)
from ada.tools.registry import RegistryFrozenError, ToolRegistry


class TestToolBootstrapC3(unittest.TestCase):
    """Test suite verifying C3 Canonical Tool Bootstrap & Identity Integration."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name).resolve()
        self.policy = Policy(
            workspace_root=self.workspace,
            capabilities=frozenset({
                Capability.READ_FILES,
                Capability.WRITE_FILES,
                Capability.EXECUTE_COMMANDS,
                Capability.USE_GIT,
                Capability.ACCESS_NETWORK,
                Capability.QUERY_MODELS,
            }),
        )
        self.network_policy = NetworkPolicy(allowed_domains=("example.com",))

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_01_all_nine_production_tools_registered(self) -> None:
        """1. Verify that registered tools set is exactly set(CANONICAL_TOOL_DEFINITIONS)."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        registered_names = {d.name for d in registry.list_definitions()}
        expected_names = set(CANONICAL_TOOL_DEFINITIONS.keys())
        self.assertEqual(registered_names, expected_names)

    def test_02_registry_frozen_after_bootstrap(self) -> None:
        """2. Verify registry.is_frozen is True and subsequent register raises RegistryFrozenError."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        self.assertTrue(registry.is_frozen)

        sample_def = ToolDefinition(name="extra_tool", description="desc")
        with self.assertRaises(RegistryFrozenError):
            registry.register(sample_def, lambda: None)

    def test_03_canonical_definition_identity_preserved(self) -> None:
        """3. Verify registry.get_definition(name) is CANONICAL_TOOL_DEFINITIONS[name] (object identity)."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        for name, expected_def in CANONICAL_TOOL_DEFINITIONS.items():
            actual_def = registry.get_definition(name)
            self.assertIs(actual_def, expected_def, f"Object identity mismatch for {name}")

    def test_04_legacy_metadata_cannot_diverge_from_canonical(self) -> None:
        """4. Verify legacy BaseTool adapter metadata strictly projects from canonical ToolDefinition."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        for name, canonical_def in CANONICAL_TOOL_DEFINITIONS.items():
            tool = registry.get(name)
            self.assertIs(tool.definition, canonical_def)
            self.assertEqual(tool.name, canonical_def.name)
            self.assertEqual(tool.input_schema, canonical_def.argument_schema)
            self.assertEqual(tool.is_mutating, canonical_def.is_mutating)

            expected_legacy_cap = derive_legacy_capability(canonical_def)
            self.assertEqual(tool.capability, expected_legacy_cap)

    def test_05_handlers_are_wired(self) -> None:
        """5. Verify that each of the 9 tools has a valid callable handler wired."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        for name in CANONICAL_TOOL_DEFINITIONS.keys():
            handler = registry.get_handler(name)
            self.assertTrue(callable(handler), f"Handler for {name} must be callable")

    def test_06_legacy_get_returns_original_basetool(self) -> None:
        """6. Verify registry.get(name) returns the BaseTool instance stored in _legacy_tools."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        for name in CANONICAL_TOOL_DEFINITIONS.keys():
            tool = registry.get(name)
            self.assertIsInstance(tool, BaseTool)
            self.assertIn(name, registry._legacy_tools)
            self.assertIs(tool, registry._legacy_tools[name])

    def test_07_bootstrap_requires_valid_environment_parameters(self) -> None:
        """7. Verify bootstrap rejects invalid workspace or policy before tool registration."""
        # workspace is None
        with self.assertRaises(TypeError):
            build_canonical_tool_registry(workspace=None, policy=self.policy)  # type: ignore

        # workspace is not a Path instance
        with self.assertRaises(TypeError):
            build_canonical_tool_registry(workspace="invalid/string/path", policy=self.policy)  # type: ignore

        # policy is None
        with self.assertRaises(ValueError):
            build_canonical_tool_registry(workspace=self.workspace, policy=None)  # type: ignore

    def test_08_post_freeze_mutation_rejected(self) -> None:
        """8. Verify that after bootstrap, registry cannot be modified by any means."""
        registry = build_canonical_tool_registry(
            workspace=self.workspace,
            policy=self.policy,
            network_policy=self.network_policy,
        )
        dummy_tool = Tool("extra_dummy", description="desc")
        with self.assertRaises(RegistryFrozenError):
            registry.register(dummy_tool)

    def test_09_application_uses_bootstrap_registry(self) -> None:
        """9. Verify application._build_base_components uses canonical bootstrap and registry is frozen."""
        from ada.application import _build_base_components

        model, dispatcher, workspace, config = _build_base_components(
            root=self.workspace,
            workspace_override=self.workspace,
        )
        registry = dispatcher.registry
        self.assertIsInstance(registry, ToolRegistry)
        self.assertTrue(registry.is_frozen)

        # Confirm all 9 canonical definitions are present and identical to CANONICAL_TOOL_DEFINITIONS
        for name, canonical_def in CANONICAL_TOOL_DEFINITIONS.items():
            self.assertTrue(registry.has(name))
            self.assertIs(registry.get_definition(name), canonical_def)
            tool = registry.get(name)
            self.assertIs(tool.definition, canonical_def)

    def test_10_legacy_capability_projection_is_deterministic(self) -> None:
        """10. Verify legacy capability projection is strictly deterministic without arbitrary fallback."""
        # Case A: Single projectable capability
        single_cap_def = ToolDefinition(
            name="single_tool",
            description="desc",
            capabilities=frozenset({ToolCapability.FS_READ}),
        )
        self.assertEqual(derive_legacy_capability(single_cap_def), Capability.READ_FILES)

        # Case B: Multiple capabilities converging to the same legacy Capability
        converging_def = ToolDefinition(
            name="converging_tool",
            description="desc",
            capabilities=frozenset({ToolCapability.VCS_READ, ToolCapability.VCS_MUTATE}),
        )
        self.assertEqual(derive_legacy_capability(converging_def), Capability.USE_GIT)

        # Case C: Multiple capabilities diverging to different legacy Capabilities -> raises ValueError
        diverging_def = ToolDefinition(
            name="diverging_tool",
            description="desc",
            capabilities=frozenset({ToolCapability.FS_READ, ToolCapability.NET_OUTBOUND}),
        )
        with self.assertRaises(ValueError):
            derive_legacy_capability(diverging_def)

        # Case D: No projectable capability -> raises ValueError
        unprojectable_def = ToolDefinition(
            name="unprojectable_tool",
            description="desc",
            capabilities=frozenset({ToolCapability.ENV_READ}),
        )
        with self.assertRaises(ValueError):
            derive_legacy_capability(unprojectable_def)

        # Case E: Empty capabilities -> raises ValueError
        empty_def = ToolDefinition(
            name="empty_tool",
            description="desc",
            capabilities=frozenset(),
        )
        with self.assertRaises(ValueError):
            derive_legacy_capability(empty_def)


if __name__ == "__main__":
    unittest.main()
