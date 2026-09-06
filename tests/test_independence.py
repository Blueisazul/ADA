import unittest
from pathlib import Path


class IndependenceTests(unittest.TestCase):
    def test_no_cline_runtime_references(self):
        root = Path(__file__).parents[1]
        forbidden = ("@cline/", "api.cline.bot", "ClinePass", "ClineAccount", "ClineProvider", "ClineWebSearch", "workos", "posthog", "langfuse", "remote-config", "feature-flags")
        for path in root.rglob("*.py"):
            if "__pycache__" in path.parts or path == Path(__file__) or "worktrees" in path.parts or "scratch" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertFalse(any(item.lower() in text.lower() for item in forbidden), path)
            self.assertNotIn("Cline-Source", text)
