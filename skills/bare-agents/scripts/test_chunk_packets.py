"""Offline tests for chunk_packets.py."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).with_name("chunk_packets.py")
spec = importlib.util.spec_from_file_location("chunk_packets", HERE)
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.py").write_text("".join(f"x{i} = {i}\n" for i in range(1, 11)), encoding="utf-8")
    (tmp_path / "test_a.py").write_text("def test():\n    assert True\n", encoding="utf-8")
    return tmp_path.resolve()


def test_packet_pairs_anchor_and_context(tree):
    p = cp.make_packet(tree, ["src/a.py:2-4"], ["test_a.py"], 16000)
    a, c = p["slices"]
    assert (a["start_line"], a["end_line"], a["reasons"]) == (2, 4, ["anchor"])
    assert a["numbered_source"].splitlines()[0] == "L2 | x2 = 2"
    assert (c["start_line"], c["end_line"], c["reasons"]) == (1, 2, ["context"])
    assert 0 < p["budget"]["used_estimated_tokens"] <= 16000


@pytest.mark.parametrize("ref,code", [("../x.py", 4), ("/etc/passwd", 4), ("src/a.py:5-99", 3), ("nope.py", 3)])
def test_bad_refs_are_refused(tree, ref, code):
    with pytest.raises(cp.PacketError) as exc:
        cp.make_packet(tree, [ref], [], 16000)
    assert exc.value.code == code


def test_budget_is_enforced(tree):
    with pytest.raises(cp.PacketError):
        cp.make_packet(tree, ["src/a.py"], [], 10)


def test_chunk_tree_cli(tree, tmp_path_factory):
    out = tmp_path_factory.mktemp("o") / "packets"
    run = subprocess.run([sys.executable, str(HERE), "--root", str(tree), "--chunk-lines", "4",
                          "--include", "*.py", "--out-dir", str(out)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    names = sorted(p.name for p in out.glob("*.json"))
    assert names == ["src_a.py_L1-4.json", "src_a.py_L5-8.json", "src_a.py_L9-10.json", "test_a.py_L1-2.json"]
    assert json.loads((out / names[2]).read_text())["slices"][0]["end_line"] == 10


def test_reveals_bug_slice_out_into_a_new_folder_crashes(tree, tmp_path_factory):
    # The documented first step: --out packets/a.json before packets/ exists.
    out = tmp_path_factory.mktemp("o") / "packets" / "a.json"
    run = subprocess.run([sys.executable, str(HERE), "--root", str(tree), "--slice", "src/a.py:2-4",
                          "--context", "test_a.py", "--out", str(out)], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert json.loads(out.read_text(encoding="utf-8"))["slices"][0]["start_line"] == 2
