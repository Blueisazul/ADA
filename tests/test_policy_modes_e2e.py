from pathlib import Path
import shutil
import tempfile
import unittest

from ada.core.controller import HostController
from ada.events.stream import EventStream
from ada.events.types import EventType
from ada.security.modes import ModeRegistry
from ada.security.policy_engine import PolicyEngine
from ada.tools.base import Tool
from ada.tools.schemas import READ_FILES


class TestPolicyModesE2E(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.mkdtemp(prefix="test_e2e_modes_")
        self.workspace = Path(self.tmp_dir).resolve()
        (self.workspace / ".git").mkdir(parents=True, exist_ok=True)
        (self.workspace / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

        self.event_stream = EventStream()
        self.emitted_events = []
        self.event_stream.subscribe(lambda evt: self.emitted_events.append(evt))

        # Build HostController with approval_callback returning True for CODE mode operations in integration test
        self.controller = HostController(
            workspace_path=self.workspace,
            root_path=self.workspace,
            approval_callback=lambda prompt: True,
            event_stream=self.event_stream,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_e2e_scenario_a_ask_mode_allows_read_and_blocks_write(self) -> None:
        sample_file = self.workspace / "sample.txt"
        sample_file.write_text("Original Ask Content", encoding="utf-8")

        session_st = self.controller.start_session(mode="ASK")
        self.assertEqual(session_st.active_mode, "ASK")

        dispatcher = self.controller.loop.dispatcher

        # Read action allowed
        out_read = dispatcher.dispatch("read_files", {"paths": ["sample.txt"]})
        self.assertIn("Original Ask Content", str(out_read))

        # 2. Write attempt in ASK mode -> Denied by PolicyEngine BEFORE checkpoint or I/O
        with self.assertRaises(PermissionError) as cm:
            dispatcher.dispatch("apply_patch", {"path": "sample.txt", "content": "Modified Ask Content"})

        self.assertIn("denied by PolicyEngine in mode 'ASK'", str(cm.exception))

        # Verify file content remains intact
        self.assertEqual(sample_file.read_text(encoding="utf-8"), "Original Ask Content")

    def test_e2e_scenario_b_architect_mode_blocks_workspace_mutation(self) -> None:
        doc_file = self.workspace / "docs" / "architecture.md"
        doc_file.parent.mkdir(parents=True, exist_ok=True)
        doc_file.write_text("# Arch Doc", encoding="utf-8")

        session_st = self.controller.start_session(mode="ARCHITECT")
        self.assertEqual(session_st.active_mode, "ARCHITECT")

        dispatcher = self.controller.loop.dispatcher

        # Inspection allowed
        out_list = dispatcher.dispatch("list_files", {"path": "docs"})
        self.assertIsNotNone(out_list)

        # Workspace mutation in ARCHITECT mode is DENIED (0 exceptions for docs/ or .ada/)
        with self.assertRaises(PermissionError) as cm:
            dispatcher.dispatch("apply_patch", {"path": "docs/architecture.md", "content": "# Modified Arch"})

        self.assertIn("denied by PolicyEngine in mode 'ARCHITECT'", str(cm.exception))
        self.assertEqual(doc_file.read_text(encoding="utf-8"), "# Arch Doc")

    def test_e2e_scenario_c_code_mode_allows_guarded_modification(self) -> None:
        code_file = self.workspace / "main.py"
        code_file.write_text("def hello(): pass\n", encoding="utf-8")

        session_st = self.controller.start_session(mode="CODE")
        self.assertEqual(session_st.active_mode, "CODE")

        dispatcher = self.controller.loop.dispatcher

        # Modification in CODE mode passes PolicyEngine -> Checkpoint -> Tool Execution
        res_write = dispatcher.dispatch("apply_patch", {"path": "main.py", "content": "def hello(): print('hello')\n"})
        self.assertIsNotNone(res_write)
        self.assertEqual(code_file.read_text(encoding="utf-8"), "def hello(): print('hello')\n")

    def test_e2e_scenario_d_mode_switching_persistence_and_events(self) -> None:
        session_st = self.controller.start_session(session_id="s_switch", mode="ASK")
        self.assertEqual(session_st.active_mode, "ASK")

        dispatcher = self.controller.loop.dispatcher
        self.assertEqual(dispatcher.active_mode, "ASK")

        # In ASK mode, mutation is denied
        with self.assertRaises(PermissionError):
            dispatcher.dispatch("apply_patch", {"path": "test.py", "content": "x=1"})

        # Switch mode to CODE via HostController.set_session_mode
        updated_st = self.controller.set_session_mode("s_switch", "CODE")
        self.assertEqual(updated_st.active_mode, "CODE")
        self.assertEqual(dispatcher.active_mode, "CODE")

        # Verify STATE_CHANGE event emitted with change_type="mode_changed"
        state_events = [
            e for e in self.emitted_events
            if e.type == EventType.STATE_CHANGE and e.payload.get("change_type") == "mode_changed"
        ]
        self.assertEqual(len(state_events), 1)
        self.assertEqual(state_events[0].payload.get("old_mode"), "ASK")
        self.assertEqual(state_events[0].payload.get("new_mode"), "CODE")

        # Verify mode persistence across process reload from SessionStore
        reloaded_st = self.controller.get_session("s_switch")
        self.assertIsNotNone(reloaded_st)
        self.assertEqual(reloaded_st.active_mode, "CODE")

        # In CODE mode, mutation is now allowed
        test_file = self.workspace / "test.py"
        dispatcher.dispatch("apply_patch", {"path": "test.py", "content": "x=1"})
        self.assertEqual(test_file.read_text(encoding="utf-8"), "x=1")

    def test_e2e_invalid_mode_switch_rejected(self) -> None:
        session_st = self.controller.start_session(session_id="s_inv", mode="CODE")
        with self.assertRaises(ValueError) as cm:
            self.controller.set_session_mode("s_inv", "SUPER_ADMIN_MODE")

        self.assertIn("Invalid mode 'SUPER_ADMIN_MODE'", str(cm.exception))
        # Mode remains unchanged
        self.assertEqual(session_st.active_mode, "CODE")


if __name__ == "__main__":
    unittest.main()
