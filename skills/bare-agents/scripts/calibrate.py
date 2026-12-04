#!/usr/bin/env python3
"""Work out how many bare agents this machine can run at once: a low, a middle and an upper setting.

How many agents run well side by side depends on the user's own machine and plan, so nothing is assumed. This
script reads the machine (logical processors, free memory, mains or battery), runs a short timed probe to see
whether the processor keeps its speed when every core is busy, and prints three settings for `--jobs`.

There are two sets, because the two kinds of agent load a machine differently:
  doers      run shell commands and tests, so they compete for the processor      low 5, middle 10, upper 16
  no tools   one-shots and readers only wait on the model                         low 6, middle 16, upper 20
Those numbers are for one measured machine (a laptop with 16 logical processors and 32 GB), from 8,960 recorded
runs: a doer's shell call took about 10 seconds with one or two agents running, 14 to 15 with three to ten, 22 with
eleven to twenty and 48 above twenty, while reading and writing files did not slow at all. Above twenty side by
side, one start in forty got no answer; at twenty or fewer, none did. They are scaled to this machine's
processors, capped by free memory (about 300 MB an agent) and lowered when the probe shows throttling.

Usage:
  calibrate.py                    print the reading and the three settings as JSON
  calibrate.py --volume middle    print only the number for that setting (for --jobs); add --kind no-tools for one-shots and readers
  calibrate.py --no-probe         skip the timed probe (about 6 seconds)
The plan's usage limit is not something this script can see: start at low on a new plan and widen from there.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import multiprocessing as mp
import os
import sys
import time

EXAMPLE = {"logical_processors": 16, "doers": {"low": 5, "middle": 10, "upper": 16}, "no_tools": {"low": 6, "middle": 16, "upper": 20}}
PER_AGENT_MB = 300          # measured: about a third of a core and 300 MB for one agent
SPARE_MB = 2000             # memory left alone for everything else
LAUNCHER_LIMIT = 16         # --jobs goes to 16; above that, split the folders over two launches
PROBE_SECONDS = 1.5


def memory_mb() -> tuple[int | None, int | None]:
    """(total, available) memory in MB, or (None, None) where it cannot be read."""
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("avail", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                        ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
        s = Status()
        s.length = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
            return s.total // 2**20, s.avail // 2**20
        return None, None
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        total = os.sysconf("SC_PHYS_PAGES") * page // 2**20
        avail = os.sysconf("SC_AVPHYS_PAGES") * page // 2**20 if "SC_AVPHYS_PAGES" in os.sysconf_names else None
        return total, avail
    except (ValueError, OSError, AttributeError):
        return None, None


def power() -> dict:
    """Mains or battery, and whether Windows battery saver is on. Unknown elsewhere."""
    if os.name != "nt":
        return {"on_mains": None, "battery_saver": None}

    class Status(ctypes.Structure):
        _fields_ = [("ac", ctypes.c_byte), ("flag", ctypes.c_byte), ("percent", ctypes.c_byte), ("saver", ctypes.c_byte),
                    ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
    s = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return {"on_mains": None, "battery_saver": None}
    return {"on_mains": {0: False, 1: True}.get(s.ac), "battery_saver": bool(s.saver)}


def _spin(seconds: float) -> int:
    end, n, x = time.perf_counter() + seconds, 0, 1
    while time.perf_counter() < end:
        for _ in range(2000):
            x = (x * 1103515245 + 12345) % 2147483648
        n += 1
    return n


def probe(cores: int) -> dict:
    """Work done by one busy core, then by every core at once. On a healthy machine the total rises with the core
    count; on a throttled one (battery saver, heat, slow efficiency cores) each core does far less when all are busy."""
    alone = _spin(PROBE_SECONDS)
    with mp.Pool(cores) as pool:
        together = sum(pool.map(_spin, [PROBE_SECONDS] * cores))
    scale = together / max(alone, 1)
    return {"speed_up_with_all_cores": round(scale, 1), "share_kept_per_core": round(scale / cores, 2)}


def settings(cores: int, avail_mb: int | None, share_kept: float | None, saver: bool | None, kind: str = "doers") -> tuple[dict, list[str]]:
    """The three settings for this machine and this kind of agent, and the reasons any were lowered."""
    notes, factor = [], cores / EXAMPLE["logical_processors"]
    out = {k: max(1, round(EXAMPLE[kind][k] * factor)) for k in ("low", "middle", "upper")}
    if saver:
        out = {k: max(1, v // 2) for k, v in out.items()}
        notes.append("Battery saver is on: every setting is halved, and timings taken now will be slower than normal.")
    elif share_kept is not None and share_kept < 0.35:
        out = {k: max(1, round(v * 0.6)) for k, v in out.items()}
        notes.append(f"With every core busy each one kept only {share_kept:.0%} of its speed: the settings are lowered by 40%.")
    if avail_mb is not None:
        cap = max(1, (avail_mb - SPARE_MB) // PER_AGENT_MB)
        if cap < out["upper"]:
            notes.append(f"Free memory allows about {cap} agents at once ({PER_AGENT_MB} MB each, {SPARE_MB} MB left spare).")
            out = {k: min(v, cap) for k, v in out.items()}
    out["low"] = min(out["low"], out["middle"])
    out["middle"] = min(out["middle"], out["upper"])
    if out["upper"] > LAUNCHER_LIMIT:
        notes.append(f"One launch runs at most {LAUNCHER_LIMIT} at once: for upper, split the folders over two launches.")
    return out, notes


def reading(run_probe: bool = True) -> dict:
    cores = os.cpu_count() or 2
    total, avail = memory_mb()
    pw = power()
    pr = probe(cores) if run_probe else None
    share = pr["share_kept_per_core"] if pr else None
    chosen, notes = settings(cores, avail, share, pw["battery_saver"])
    quiet, more = settings(cores, avail, share, pw["battery_saver"], "no_tools")
    notes += [n for n in more if n not in notes]
    if pw["on_mains"] is False:
        notes.append("Running on battery: plug in before a long wave.")
    notes.append("The plan's usage limit is not measured here: start at low on a new plan and widen while the wave runs.")
    return {"machine": {"logical_processors": cores, "memory_mb": total, "memory_free_mb": avail, **pw}, "probe": pr,
            "agents_at_once": chosen, "no_tools_at_once": quiet, "notes": notes,
            "example": "Scaled from one laptop with 16 logical processors: doers 5, 10 and 16 at once; one-shots and readers 6, 16 and 20."}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--volume", choices=("low", "middle", "upper"), help="Print only this setting's number")
    ap.add_argument("--kind", choices=("doers", "no-tools"), default="doers", help="Which kind of agent --volume is for (default doers)")
    ap.add_argument("--no-probe", action="store_true", help="Skip the timed probe")
    a = ap.parse_args(argv)
    r = reading(not a.no_probe)
    if a.volume:
        chosen = r["agents_at_once" if a.kind == "doers" else "no_tools_at_once"]
        print(min(chosen[a.volume], LAUNCHER_LIMIT) if a.volume != "upper" else chosen["upper"])
    else:
        print(json.dumps(r, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
