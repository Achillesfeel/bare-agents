"""Offline regression tests for the encoding and environment faults in run_tool_worker.py and run_worker.py.

No claude call: each test swaps the claude command for a small Python child that writes UTF-8 bytes
and reports which environment variables it received. Run with: python -m unittest -v test_launcher_fixes
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tw = _load("run_tool_worker")
rw = _load("run_worker")

NON_ASCII = "Łódź Đ café ✓"   # Ł is C5 81 and Đ is C4 90 in UTF-8; 0x81 and 0x90 are undefined in cp1252

# Child stand-in for claude: echoes the prompt (last argv item, or stdin with --stdin) and its env names,
# writing UTF-8 bytes as claude does.
CHILD = r"""
import json, os, sys
use_stdin = "--stdin" in sys.argv
prompt = sys.stdin.buffer.read().decode("utf-8") if use_stdin else sys.argv[-1]
inner = json.dumps({"echo": prompt, "env": sorted(k.upper() for k in os.environ), "text": %r}, ensure_ascii=False)
if "stream-json" in sys.argv:
    ev = {"type": "system", "subtype": "init", "skills": [inner]}
    sys.stdout.buffer.write((json.dumps(ev, ensure_ascii=False) + "\n").encode("utf-8"))
else:
    out = {"result": inner, "is_error": False, "subtype": "success", "usage": {"input_tokens": 7}}
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
""" % NON_ASCII

FAKE_CMD = [sys.executable, "-c", CHILD, "--output-format", "json", "--max-turns", "5"]

ENV_FIXTURE = {
    "GH_TOKEN": "secret-gh", "GITHUB_TOKEN": "secret-gh2", "AWS_SECRET_ACCESS_KEY": "secret-aws",
    "ANTHROPIC_API_KEY": "fake-key", "CLAUDE_CONFIG_DIR": "fake-dir", "CLAUDECODE": "1", "MY_EXTRA": "x",
}
# What a session sets for itself. None of it is an agent's, and --pass-env does not change that.
SESSION_OWN = ("CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_SESSION_ID",
               "CLAUDE_CODE_SESSION_ACCESS_TOKEN", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_PID")
CLAUDE_OTHER = ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH", "CLAUDE_EFFORT", "CLAUDE_SOMETHING_NEW")
CLAUDE_NEEDED = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                 "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_GIT_BASH_PATH")
ENV_FIXTURE.update({n: "fake" for n in SESSION_OWN + CLAUDE_OTHER + CLAUDE_NEEDED})
# Windows facts about the machine. Without them a tool in the worker expands %SystemDrive% or %ProgramData% to the
# literal text and writes there: a folder named "%SystemDrive%" was found in a worker's folder on 2 Dec 2026.
# Set here on every OS (the real value where there is one), so Linux CI sees the allow-list lose one too.
MACHINE_FACTS = ("SYSTEMDRIVE", "PROGRAMDATA", "PROGRAMFILES", "WINDIR")
ENV_FIXTURE.update({n: os.environ.get(n, "fake") for n in MACHINE_FACTS})
PROBE_REPLY = mock.Mock(stdout='{"usage": {"input_tokens": 7}}', stderr="", returncode=0)


class Base(unittest.TestCase):
    def setUp(self):
        # In a Windows venv, python.exe is a launcher that starts the real Python as its child. Killing the
        # launcher (listed_skills does) can leave that child holding this folder for a moment, and the clean-up
        # then fails with WinError 32. The folder is in TEMP either way.
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        p = mock.patch.dict(os.environ, ENV_FIXTURE)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def check_env(self, names, extra_passed=False):
        names = set(names)
        for leaked in ("GH_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "CLAUDECODE", *SESSION_OWN, *CLAUDE_OTHER):
            self.assertNotIn(leaked, names, f"{leaked} reached the worker")
        for kept in ("PATH", "ANTHROPIC_API_KEY", *CLAUDE_NEEDED):
            self.assertIn(kept, names)
        for machine_fact in MACHINE_FACTS:
            self.assertIn(machine_fact, names, f"{machine_fact} did not reach the worker")
        if os.name == "nt":
            self.assertIn("SYSTEMROOT", names)
        self.assertEqual("MY_EXTRA" in names, extra_passed)


class ToolWorkerEncoding(Base):
    def test_run_one_decodes_utf8_output(self):
        row = tw.run_one(FAKE_CMD, self.dir, "do {NAME} " + NON_ASCII, 60)
        inner = json.loads(row["report"])
        self.assertEqual(inner["text"], NON_ASCII)
        self.assertEqual(inner["echo"], f"do {self.dir.name} {NON_ASCII}")
        self.assertIn(NON_ASCII, (self.dir / "result.json").read_text(encoding="utf-8"))

    def test_probe_decodes_utf8_output(self):
        self.assertEqual(tw.probe(FAKE_CMD, self.dir, 60), {"input_tokens": 7, "cost_usd": None})


class ToolWorkerEnv(Base):
    def test_run_one_env_allow_list(self):
        self.check_env(json.loads(tw.run_one(FAKE_CMD, self.dir, "x", 60)["report"])["env"])

    def test_listed_skills_env_allow_list(self):
        self.check_env(json.loads(tw.listed_skills(FAKE_CMD, self.dir, 60)[0])["env"])

    def test_pass_env_adds_a_name(self):
        with mock.patch.object(tw, "PASS_ENV", ["MY_EXTRA"]):
            self.check_env(json.loads(tw.run_one(FAKE_CMD, self.dir, "x", 60)["report"])["env"], extra_passed=True)

    def test_pass_env_never_adds_the_sessions_own_names(self):
        with mock.patch.object(tw, "PASS_ENV", ["MY_EXTRA", "CLAUDECODE", *SESSION_OWN]):
            self.check_env(json.loads(tw.run_one(FAKE_CMD, self.dir, "x", 60)["report"])["env"], extra_passed=True)

    def test_probe_env_allow_list(self):
        with mock.patch.object(tw.subprocess, "run", return_value=PROBE_REPLY) as run:
            tw.probe(FAKE_CMD, self.dir, 60)
        self.check_env(n.upper() for n in run.call_args.kwargs["env"])

    def test_cli_pass_env_option(self):
        with mock.patch.object(tw, "PASS_ENV", []), mock.patch.object(sys, "argv", [
                "run_tool_worker.py", "--prompt-file", "p", "--dirs", "d", "--model", "bad model!", "--tools", "Read",
                "--budget-usd", "1", "--jobs", "1", "--pass-env", "MY_EXTRA", "--pass-env", "OTHER"]), \
                mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                tw.main()
            self.assertEqual(tw.PASS_ENV, ["MY_EXTRA", "OTHER"])


class WorkerEncodingAndEnv(Base):
    def run_packet(self):
        packet = self.dir / "p.json"
        packet.write_text(json.dumps({"slices": [], "note": NON_ASCII}, ensure_ascii=False), encoding="utf-8")
        with mock.patch.object(rw, "worker_cmd", lambda *a, **k: FAKE_CMD + ["--stdin"]):
            return rw.run_one("task " + NON_ASCII, packet, "sonnet", None, 60)

    def test_run_one_sends_and_reads_utf8(self):
        res = self.run_packet()
        self.assertIsNotNone(res["worker"], res["validation"])
        self.assertEqual(res["worker"]["text"], NON_ASCII)
        self.assertIn("task " + NON_ASCII, res["worker"]["echo"])
        self.assertIn(NON_ASCII, res["worker"]["echo"].split("SLICE PACKET", 1)[1])

    def test_probe_overhead_decodes_utf8(self):
        with mock.patch.object(rw, "worker_cmd", lambda *a, **k: FAKE_CMD + ["--stdin"]):
            self.assertEqual(rw.probe_overhead("sonnet", 60), {"input_tokens": 7, "cost_usd": None})

    def test_run_one_env_allow_list(self):
        self.check_env(self.run_packet()["worker"]["env"])

    def test_pass_env_adds_a_name(self):
        with mock.patch.object(rw, "PASS_ENV", ["MY_EXTRA"]):
            self.check_env(self.run_packet()["worker"]["env"], extra_passed=True)

    def test_pass_env_never_adds_the_sessions_own_names(self):
        with mock.patch.object(rw, "PASS_ENV", ["MY_EXTRA", "CLAUDECODE", *SESSION_OWN]):
            self.check_env(self.run_packet()["worker"]["env"], extra_passed=True)

    def test_probe_env_allow_list(self):
        with mock.patch.object(rw.subprocess, "run", return_value=PROBE_REPLY) as run:
            rw.probe_overhead("sonnet", 60)
        self.check_env(n.upper() for n in run.call_args.kwargs["env"])

    def test_cli_pass_env_option(self):
        with mock.patch.object(rw, "PASS_ENV", []), mock.patch.object(sys, "argv", [
                "run_worker.py", "--task", "t", "--packet", "p", "--model", "bad model!",
                "--pass-env", "MY_EXTRA"]), mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                rw.main()
            self.assertEqual(rw.PASS_ENV, ["MY_EXTRA"])


if __name__ == "__main__":
    unittest.main()
