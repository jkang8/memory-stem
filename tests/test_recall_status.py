import os
import sys
import types
import unittest
from unittest import mock

# provider imports Hermes; stub just enough to load it outside the gateway
m = types.ModuleType("agent.memory_provider")
m.MemoryProvider, m.RecallStatus, m.is_trivial_prompt = object, (lambda *a: a), (lambda q: False)
sys.modules.setdefault("agent", types.ModuleType("agent"))
sys.modules.setdefault("agent.memory_provider", m)

from memory_stem import provider  # noqa: E402


class RecallStatusTest(unittest.TestCase):
    def test_env_hides_status_line(self):
        p = provider.VaultMemoryProvider()
        p._status = ("🧠 Memory: x", 1)
        with mock.patch.dict(os.environ, {"MEMORY_STEM_RECALL_STATUS": "0"}):
            self.assertIsNone(p.recall_status())
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MEMORY_STEM_RECALL_STATUS", None)
            self.assertEqual(p.recall_status(), ("🧠 Memory: x", 1))


if __name__ == "__main__":
    unittest.main()
