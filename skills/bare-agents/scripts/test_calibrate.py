"""Offline tests for calibrate.py: how the three settings scale and when they are lowered. No agent starts."""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("calibrate", Path(__file__).with_name("calibrate.py"))
cal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cal)


def test_the_measured_machine_gets_its_own_numbers_back():
    got, notes = cal.settings(16, 14_000, 0.6, False)
    assert got == {"low": 5, "middle": 10, "upper": 16}
    quiet, notes = cal.settings(16, 14_000, 0.6, False, "no_tools")
    assert quiet == {"low": 6, "middle": 16, "upper": 20}
    assert any("two launches" in n for n in notes)


def test_settings_scale_with_the_processor_count():
    assert cal.settings(8, 32_000, 0.8, False)[0] == {"low": 2, "middle": 5, "upper": 8}
    assert cal.settings(32, 64_000, 0.8, False, "no_tools")[0] == {"low": 12, "middle": 32, "upper": 40}


def test_a_tiny_machine_still_gets_one_agent():
    got, _ = cal.settings(1, 8_000, 0.9, False)
    assert got["low"] >= 1 and got["low"] <= got["middle"] <= got["upper"]


def test_free_memory_caps_every_setting():
    got, notes = cal.settings(16, 3_500, 0.6, False, "no_tools")      # (3500 - 2000) / 300 = 5 agents
    assert got == {"low": 5, "middle": 5, "upper": 5}
    assert any("Free memory allows about 5" in n for n in notes)


def test_battery_saver_halves_the_settings_and_says_so():
    got, notes = cal.settings(16, 14_000, 0.6, True)
    assert got == {"low": 2, "middle": 5, "upper": 8}
    assert any("Battery saver is on" in n for n in notes)


def test_a_throttled_processor_lowers_the_settings():
    got, notes = cal.settings(16, 14_000, 0.2, False)
    assert got == {"low": 3, "middle": 6, "upper": 10}
    assert any("kept only 20%" in n for n in notes)


def test_unknown_memory_and_no_probe_change_nothing():
    assert cal.settings(16, None, None, None)[0] == {"low": 5, "middle": 10, "upper": 16}


def test_volume_prints_one_number(monkeypatch, capsys):
    monkeypatch.setattr(cal, "reading", lambda run_probe=True: {"agents_at_once": {"low": 5, "middle": 10, "upper": 16},
                                                                "no_tools_at_once": {"low": 6, "middle": 20, "upper": 27}})
    assert cal.main(["--volume", "middle"]) == 0
    assert capsys.readouterr().out.strip() == "10"
    cal.main(["--volume", "middle", "--kind", "no-tools"])
    assert capsys.readouterr().out.strip() == "16"        # one launch runs at most 16
    cal.main(["--volume", "upper", "--kind", "no-tools"])
    assert capsys.readouterr().out.strip() == "16"        # printed 27, which every launcher refused as --jobs


def test_full_reading_is_json_with_the_three_settings(monkeypatch, capsys):
    monkeypatch.setattr(cal, "probe", lambda cores: {"speed_up_with_all_cores": 8.0, "share_kept_per_core": 0.5})
    assert cal.main([]) == 0
    got = json.loads(capsys.readouterr().out)
    assert set(got["agents_at_once"]) == set(got["no_tools_at_once"]) == {"low", "middle", "upper"}
    assert got["machine"]["logical_processors"] >= 1 and "usage limit" in got["notes"][-1]
