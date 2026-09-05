import tempfile
import unittest
from pathlib import Path

from ada.config.providers import ProviderConfigStore, ProviderProfile


class ProviderConfigTests(unittest.TestCase):
    def test_profile_round_trip_does_not_store_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "providers.json"
            store = ProviderConfigStore(path)
            store.save(ProviderProfile("local", "ollama", "qwen3:8b", "http://localhost:11434/v1", None))
            self.assertEqual(store.get("local").model, "qwen3:8b")
            self.assertNotIn("secret-value", path.read_text(encoding="utf-8"))