"""Offline tests: run_tool_worker.py passes the user's PreToolUse guard hooks to every worker.

No claude call. Run with: python -m unittest -v test_guards
"""
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("run_tool_worker", HERE / "run_tool_worker.py")
tw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tw)

GROUPS = [{"matcher": "Bash|PowerShell", "hooks": [{"type": "command", "command": 'pwsh -File "C:/a b/guard.ps1"'}]}]


class Guards(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _settings(self, data) -> Path:
        p = self.tmp / "settings.json"
        p.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return p

    def test_reads_pretooluse_groups(self):
        p = self._settings({"hooks": {"PreToolUse": GROUPS, "Stop": [{"hooks": []}]}, "model": "x"})
        self.assertEqual(tw.guard_hooks(p), GROUPS)

    def test_no_hooks_key(self):
        self.assertEqual(tw.guard_hooks(self._settings({"model": "x"})), [])

    def test_missing_file(self):
        self.assertEqual(tw.guard_hooks(self.tmp / "nope.json"), [])

    def test_broken_json(self):
        self.assertEqual(tw.guard_hooks(self._settings("{not json")), [])

    def test_wrong_shapes(self):
        self.assertEqual(tw.guard_hooks(self._settings({"hooks": {"PreToolUse": {"a": 1}}})), [])
        self.assertEqual(tw.guard_hooks(self._settings([1, 2])), [])

    def test_settings_file_holds_only_the_guards(self):
        out = tw.write_guard_settings(GROUPS)
        try:
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), {"hooks": {"PreToolUse": GROUPS}})
        finally:
            out.unlink()

    def test_no_file_without_hooks(self):
        self.assertIsNone(tw.write_guard_settings([]))

    def test_worker_cmd_carries_settings(self):
        cmd = tw.worker_cmd("sonnet", ["Bash"], False, 1.0, 5, None, Path("g.json"))
        self.assertEqual(cmd[cmd.index("--settings") + 1], "g.json")
        self.assertNotIn("--dangerously-skip-permissions", cmd)

    def test_worker_cmd_without_guards(self):
        self.assertNotIn("--settings", tw.worker_cmd("sonnet", ["Bash"], False, 1.0, 5))


if __name__ == "__main__":
    unittest.main()
