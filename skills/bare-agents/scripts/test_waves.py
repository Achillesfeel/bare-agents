"""Offline tests for wide waves in run_tool_worker.py: the process-tree kill, per-key caps, stagger and the live
control file (the faults a 198-agent run met on 3 Dec 2026).

No claude call. claude is swapped either for a small Python child that receives the real command line, or for an
in-process stand-in of run_one that records when the launcher started it. Every process a test starts is stopped
before the test ends. Run with: python -m unittest -v test_waves
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).parent
spec = importlib.util.spec_from_file_location("run_tool_worker", HERE / "run_tool_worker.py")
tw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tw)


# The grandchild: appends a line to argv[1] every 0.2 s. It ends by itself after 20 s, so a failing run leaves
# nothing behind for long; that is longer than the worker's own 12 s, so a test can tell "killed" from "ended".
GRAND = r"""
import sys, time
end = time.time() + 20
while time.time() < end:
    with open(sys.argv[1], "a", encoding="utf-8") as f:
        f.write("tick\n")
    time.sleep(0.2)
"""

# The stand-in for claude. argv[1] is the mode, the rest the real command line (the prompt last).
# "tree": start the grandchild on ticks.txt in the folder, then wait 12 s as a stuck agent would.
STAND_IN = r"""
import json, subprocess, sys, time
mode = sys.argv[1]
if mode == "tree":
    subprocess.Popen([sys.executable, "-c", %r, "ticks.txt"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(12)
if mode == "tree-pipe":   # the grandchild keeps the worker's stdout and stderr open, as a shell's child can
    subprocess.Popen([sys.executable, "-c", %r, "ticks.txt"], stdin=subprocess.DEVNULL)
    time.sleep(12)
if mode == "timed":   # its own start and end time, around 1.5 s of work
    start = time.time()
    time.sleep(1.5)
    with open("times.json", "w", encoding="utf-8") as f:
        json.dump({"start": start, "end": time.time()}, f)
print(json.dumps({"is_error": False, "subtype": "success", "result": "done", "num_turns": 1, "total_cost_usd": 0.01}))
""" % (GRAND, GRAND)


def size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def most_at_once(spans) -> int:
    """The most (start, end) spans open at one moment."""
    edges = sorted([(s, 1) for s, _ in spans] + [(e, -1) for _, e in spans], key=lambda x: (x[0], x[1]))
    most = now = 0
    for _, step in edges:
        now += step
        most = max(most, now)
    return most


def wait_for(cond, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class Wave(unittest.TestCase):
    """Runs main() on n folders with the load check passed and claude stood in for."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for target, name, value in ((tw.shutil, "which", lambda name: "/usr/bin/claude"),
                                    (tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        (self.dir / "t.md").write_text("Work in {DIR}", encoding="utf-8")

    def folders(self, names, keys=None):
        dirs = []
        for i, name in enumerate(names):
            d = self.dir / name
            d.mkdir()
            if keys and keys[i] is not None:
                (d / "KEY.txt").write_text(keys[i] + "\nsecond line is not the key\n", encoding="utf-8")
            dirs.append(str(d))
        return dirs

    def launch(self, dirs, *extra, jobs="2"):
        out = self.dir / "out.jsonl"
        argv = ["run_tool_worker.py", "--prompt-file", str(self.dir / "t.md"), "--dirs", *dirs, "--model", "sonnet",
                "--tools", "Bash", "--budget-usd", "1", "--jobs", jobs, "--confirm-count", str(len(dirs)),
                "--pulse-seconds", "0", "--out", str(out), *extra]
        err = io.StringIO()
        with mock.patch.object(sys, "argv", argv), mock.patch.object(sys, "stderr", err):
            try:
                code = tw.main()
            except SystemExit as exc:
                code = exc.code
        rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] if out.exists() else []
        return code, err.getvalue(), rows

    def stand_in(self, mode):
        """Swap claude for the stand-in child, which receives the real command line."""
        real = tw.worker_cmd
        p = mock.patch.object(tw, "worker_cmd", lambda *a, **k: [sys.executable, "-c", STAND_IN, mode, *real(*a, **k)[1:]])
        p.start()
        self.addCleanup(p.stop)

    def recorder(self, seconds=0.3, on_start=None):
        """Swap run_one for an in-process stand-in that notes when the launcher started each folder. seconds is
        how long each works: a number, or {folder name: number}. Returns the list it fills with
        [folder name, start, end] in start order."""
        log, log_lock = [], threading.Lock()

        def fake(cmd, folder, template, timeout):
            with log_lock:
                entry = [folder.name, time.monotonic(), None]
                log.append(entry)
            if on_start:
                on_start(folder.name)
            time.sleep(seconds[folder.name] if isinstance(seconds, dict) else seconds)
            entry[2] = time.monotonic()
            return {"folder": str(folder), "ok": True, "cost_usd": 0.01, "turns": 1, "report": "done", "error": None}

        p = mock.patch.object(tw, "run_one", fake)
        p.start()
        self.addCleanup(p.stop)
        return log

    def assert_stopped_growing(self, ticks: Path):
        self.assertGreater(size(ticks), 0, "the grandchild never ran")
        before = size(ticks)
        time.sleep(1.0)   # five ticks' time
        self.assertEqual(size(ticks), before, "the grandchild is still running")


class PerKey(Wave):
    def test_never_more_than_n_of_one_key_at_once(self):
        self.stand_in("timed")
        keys = ["A", "A", "A", "A", "B", "B"]
        dirs = self.folders([f"w{i}" for i in range(6)], keys)
        code, err, rows = self.launch(dirs, "--key-file", "KEY.txt", "--per-key", "2", jobs="4")
        self.assertEqual(code, 0, err)
        spans = {d: json.loads((Path(d) / "times.json").read_text(encoding="utf-8")) for d in dirs}
        of_a = [(spans[d]["start"], spans[d]["end"]) for d, k in zip(dirs, keys) if k == "A"]
        self.assertEqual(most_at_once(of_a), 2, "key A: the cap is 2, and 2 should have run together")
        self.assertGreaterEqual(most_at_once([(s["start"], s["end"]) for s in spans.values()]), 3,
                                "the other key should have used the free slots")

    def test_each_row_carries_its_key(self):
        self.recorder(0)
        dirs = self.folders(["w0", "w1"], ["proj-a", None])
        code, err, rows = self.launch(dirs, "--key-file", "KEY.txt", "--per-key", "1")
        self.assertEqual(code, 0, err)
        # A folder without the key file is its own key: its path.
        self.assertEqual(sorted(r["key"] for r in rows), sorted(["proj-a", str(Path(dirs[1]).resolve())]))

    def test_a_row_has_no_key_without_key_file(self):
        self.recorder(0)
        code, err, rows = self.launch(self.folders(["w0"]))
        self.assertEqual(code, 0, err)
        self.assertNotIn("key", rows[0])

    def test_a_freed_slot_goes_to_the_first_waiting_folder_under_its_cap(self):
        log = self.recorder({"a1": 0.3, "b1": 1.5, "a2": 0.1, "c1": 0.1})
        dirs = self.folders(["a1", "a2", "b1", "c1"], ["A", "A", "B", "C"])
        code, err, _ = self.launch(dirs, "--key-file", "KEY.txt", "--per-key", "1", jobs="2")
        self.assertEqual(code, 0, err)
        # a2 waits for a1 (same key); b1 takes the free slot; when a1 ends (well before b1), a2 comes before c1,
        # as in the folder order.
        self.assertEqual([name for name, *_ in log], ["a1", "b1", "a2", "c1"])

    def test_folder_order_is_kept_without_keys(self):
        log = self.recorder(0.05)
        code, err, _ = self.launch(self.folders(["w2", "w0", "w1"]), jobs="1")
        self.assertEqual(code, 0, err)
        self.assertEqual([name for name, *_ in log], ["w2", "w0", "w1"])


def gaps(log):
    starts = [start for _, start, _ in log]
    return [b - a for a, b in zip(starts, starts[1:])]


class Stagger(Wave):
    def test_starts_are_at_least_stagger_apart(self):
        log = self.recorder(2.5)
        code, err, _ = self.launch(self.folders(["w0", "w1", "w2"]), "--stagger", "0.4", jobs="3")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(log), 3)
        self.assertTrue(all(g >= 0.39 for g in gaps(log)), gaps(log))
        self.assertLess(log[-1][1] - log[0][1], 2.5, "all three should have started while the first still ran")

    def test_a_negative_stagger_is_refused(self):
        code, err, _ = self.launch(self.folders(["w0"]), "--stagger", "-1")
        self.assertEqual(code, 2, err)
        self.assertIn("--stagger must be 0 or more", err)


class Control(Wave):
    """--control FILE: re-read while the wave runs (every 0.1 s here instead of about once a second)."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(tw, "CONTROL_EVERY", 0.1)
        p.start()
        self.addCleanup(p.stop)
        self.control = self.dir / "control.json"

    def set_control(self, data):
        tmp = self.control.with_suffix(".tmp")
        tmp.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.control)

    def changes(self, err):
        return [line for line in err.splitlines() if line.startswith("run_tool_worker: control: ")]

    def test_jobs_widens_a_running_wave(self):
        log = self.recorder({"w0": 1.5, "w1": 1.0, "w2": 1.0, "w3": 1.0},
                            on_start=lambda name: name == "w0" and self.set_control({"jobs": 3}))
        code, err, rows = self.launch(self.folders(["w0", "w1", "w2", "w3"]), "--control", str(self.control), jobs="1")
        self.assertEqual(code, 0, err)
        self.assertEqual(most_at_once([(s, e) for _, s, e in log]), 3)
        self.assertEqual(self.changes(err), ["run_tool_worker: control: jobs 1 -> 3"])
        self.assertEqual(len(rows), 4, "--out keeps one line per worker")

    def test_per_key_raises_a_running_cap(self):
        log = self.recorder(1.0, on_start=lambda name: name == "w0" and self.set_control({"per_key": 2}))
        dirs = self.folders(["w0", "w1", "w2"], ["A", "A", "A"])
        code, err, _ = self.launch(dirs, "--key-file", "KEY.txt", "--per-key", "1", "--control", str(self.control),
                                   jobs="3")
        self.assertEqual(code, 0, err)
        self.assertEqual(most_at_once([(s, e) for _, s, e in log]), 2)
        self.assertEqual(self.changes(err), ["run_tool_worker: control: per_key 1 -> 2"])

    def test_stagger_from_the_control_file(self):
        self.set_control({"stagger": 0.4})
        log = self.recorder(2.5)
        code, err, _ = self.launch(self.folders(["w0", "w1", "w2"]), "--control", str(self.control), jobs="3")
        self.assertEqual(code, 0, err)
        self.assertTrue(all(g >= 0.39 for g in gaps(log)), gaps(log))
        self.assertEqual(self.changes(err), ["run_tool_worker: control: stagger 0 -> 0.4"])

    def test_pause_starts_nothing_new_and_lets_running_workers_finish(self):
        resumed = []

        def resume_later():   # well after w0 has finished, so the pause alone holds w1 back
            time.sleep(2.0)
            resumed.append(time.monotonic())
            self.set_control({"pause": False})

        def on_start(name):
            if name == "w0":
                self.set_control({"pause": True})
                threading.Thread(target=resume_later, daemon=True).start()

        log = self.recorder({"w0": 1.0, "w1": 0.1}, on_start=on_start)
        code, err, rows = self.launch(self.folders(["w0", "w1"]), "--control", str(self.control), jobs="1")
        self.assertEqual(code, 0, err)
        self.assertTrue(all(r["ok"] for r in rows) and len(rows) == 2, rows)
        self.assertLess(log[0][2], resumed[0], "w0 should have finished during the pause")
        self.assertGreaterEqual(log[1][1], resumed[0], "w1 started during the pause")
        self.assertEqual(self.changes(err), ["run_tool_worker: control: pause false -> true",
                                             "run_tool_worker: control: pause true -> false"])

    def test_a_missing_control_file_is_one_warning(self):
        self.recorder(0.5)
        code, err, rows = self.launch(self.folders(["w0", "w1"]), "--control", str(self.control), jobs="1")
        self.assertEqual(code, 0, err)
        self.assertEqual(len([line for line in err.splitlines() if "control file" in line]), 1, err)
        self.assertEqual(len(rows), 2)

    def test_bad_json_is_one_warning_and_changes_nothing(self):
        self.set_control("{not json")
        log = self.recorder(0.5)
        code, err, _ = self.launch(self.folders(["w0", "w1", "w2"]), "--control", str(self.control), jobs="1")
        self.assertEqual(code, 0, err)
        self.assertEqual(len([line for line in err.splitlines() if "control file" in line]), 1, err)
        self.assertEqual(most_at_once([(s, e) for _, s, e in log]), 1)

    def test_bad_values_are_one_warning_each_and_good_ones_apply(self):
        self.set_control({"jobs": 17, "stagger": -1, "pause": "yes", "per_key": 2, "width": 4})
        log = self.recorder(0.5, on_start=lambda name: name == "w1" and self.set_control(
            {"jobs": 2, "stagger": -1, "pause": "yes", "per_key": 2, "width": 4}))
        code, err, _ = self.launch(self.folders(["w0", "w1", "w2", "w3"]), "--control", str(self.control), jobs="1")
        self.assertEqual(code, 0, err)
        warnings = [line for line in err.splitlines() if "control file" in line]
        self.assertEqual(len(warnings), 5, err)   # jobs 17, stagger -1, pause "yes", per_key without --key-file, width
        for word in ("jobs", "stagger", "pause", "per_key", "width"):
            self.assertTrue(any(word in w for w in warnings), (word, warnings))
        self.assertEqual(self.changes(err), ["run_tool_worker: control: jobs 1 -> 2"])
        self.assertEqual(most_at_once([(s, e) for _, s, e in log[:1]]), 1)


class TreeKill(Wave):
    def test_timeout_kills_the_grandchild(self):
        self.stand_in("tree")
        dirs = self.folders(["w0"])
        # 5 s: on a busy PC the two Python starts before the first tick took more than 1 s.
        code, err, rows = self.launch(dirs, "--timeout", "5", jobs="1")
        self.assertEqual([r["error"] for r in rows], ["timed out after 5s"], err)
        self.assertEqual(code, 10, err)
        self.assert_stopped_growing(Path(dirs[0]) / "ticks.txt")

    def test_timeout_returns_promptly_when_the_grandchild_holds_the_output_pipe(self):
        # Before 1.2.0 the launcher killed only the worker, then waited for its output pipe to close: with a
        # grandchild holding that pipe, it waited as long as the grandchild ran.
        self.stand_in("tree-pipe")
        dirs = self.folders(["w0"])
        t0 = time.monotonic()
        code, err, rows = self.launch(dirs, "--timeout", "5", jobs="1")
        self.assertLess(time.monotonic() - t0, 12, "the launcher waited for the grandchild")
        self.assertEqual([r["error"] for r in rows], ["timed out after 5s"], err)
        self.assert_stopped_growing(Path(dirs[0]) / "ticks.txt")

    @unittest.skipUnless(os.name == "nt", "the job object and its taskkill fallback are Windows only")
    def test_without_a_job_object_taskkill_stops_the_tree_and_says_so_once(self):
        class NoJobs:   # kernel32 as seen by the launcher, refusing to make a job object
            @staticmethod
            def CreateJobObjectW(*a):
                return None

        self.stand_in("tree")
        dirs = self.folders(["w0", "w1"])
        with mock.patch.object(tw, "_kernel32", NoJobs()):
            code, err, rows = self.launch(dirs, "--timeout", "5", jobs="2")
        self.assertEqual([r["error"] for r in rows], ["timed out after 5s"] * 2, err)
        self.assertEqual(err.count("could not put a worker in a Windows job object"), 1, err)
        for d in dirs:
            self.assert_stopped_growing(Path(d) / "ticks.txt")

    def test_interrupt_kills_the_grandchild(self):
        import _thread
        self.stand_in("tree")
        dirs = self.folders(["w0"])
        ticks = Path(dirs[0]) / "ticks.txt"

        def interrupt():
            if wait_for(lambda: size(ticks) > 0):
                _thread.interrupt_main()

        threading.Thread(target=interrupt, daemon=True).start()
        t0 = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            self.launch(dirs, jobs="1")
        self.assertLess(time.monotonic() - t0, 8, "the launcher waited for its worker instead of stopping it")
        self.assert_stopped_growing(ticks)

    @unittest.skipUnless(os.name == "nt", "a launcher killed hard can clean up only through a Windows job object")
    def test_launcher_killed_hard_takes_the_tree_with_it(self):
        self.stop_launcher_and_check(lambda launcher: launcher.kill())

    @unittest.skipIf(os.name == "nt", "POSIX signals; on Windows a terminate is a hard kill, tested above")
    def test_sigterm_to_the_launcher_stops_the_tree(self):
        import signal
        self.stop_launcher_and_check(lambda launcher: launcher.send_signal(signal.SIGTERM))

    def stop_launcher_and_check(self, stop):
        """Run the launcher in its own process with the "tree" stand-in, stop it with stop(), check the grandchild."""
        dirs = self.folders(["w0"])
        ticks = Path(dirs[0]) / "ticks.txt"
        driver = r"""
import importlib.util, json, sys
launcher, stand_in, prompt, folder = sys.argv[1:5]
spec = importlib.util.spec_from_file_location("run_tool_worker", launcher)
tw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tw)
tw.shutil.which = lambda name: "/usr/bin/claude"
tw.probe = lambda cmd, folder, timeout: {"input_tokens": 6000, "cost_usd": 0}
real = tw.worker_cmd
tw.worker_cmd = lambda *a, **k: [sys.executable, "-c", stand_in, "tree", *real(*a, **k)[1:]]
sys.argv = ["run_tool_worker.py", "--prompt-file", prompt, "--dirs", folder, "--model", "sonnet",
            "--tools", "Bash", "--budget-usd", "1", "--jobs", "1", "--pulse-seconds", "0"]
sys.exit(tw.main())
"""
        launcher = subprocess.Popen([sys.executable, "-c", driver, str(HERE / "run_tool_worker.py"), STAND_IN,
                                     str(self.dir / "t.md"), dirs[0]],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            self.assertTrue(wait_for(lambda: size(ticks) > 0), "the grandchild never started")
            stop(launcher)
            launcher.wait(15)
        finally:
            launcher.kill()
            launcher.wait()
        time.sleep(0.3)   # the system closes the dead launcher's handles
        self.assert_stopped_growing(ticks)


class Options(Wave):
    def test_jobs_16_is_accepted(self):
        # Exit 12 is the stubbed heavy load check: the value got past the option checks, and no worker starts.
        with mock.patch.object(tw, "probe", lambda cmd, folder, timeout: {"input_tokens": 43000, "cost_usd": 0}):
            code, err, _ = self.launch(self.folders(["w0"]), jobs="16")
        self.assertEqual(code, 12, err)

    def test_jobs_17_is_refused(self):
        code, err, _ = self.launch(self.folders(["w0"]), jobs="17")
        self.assertEqual(code, 2, err)
        self.assertIn("--jobs must be between 1 and 16", err)

    def test_per_key_without_key_file_is_exit_4(self):
        code, err, _ = self.launch(self.folders(["w0"]), "--per-key", "2")
        self.assertEqual(code, 4, err)
        self.assertIn("--per-key needs --key-file", err)


if __name__ == "__main__":
    unittest.main()
