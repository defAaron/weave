"""Keep the machine comparable between runs. macOS, standard library only. Reads, never changes.

  machine.py wait LOG     block until the machine is quiet (exit 1 after 30 minutes)
  machine.py watch LOG    append a sample every 5 s until stopped

Both append JSON lines to LOG. ``analyze.py`` uses the samples to find disturbed runs.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MIN_IDLE_PERCENT = 75.0
MIN_FREE_MEMORY_PERCENT = 30
QUIET_CHECKS = 3
"""Quiet readings in a row, each over about 10 s."""
GIVE_UP_S = 1800
SAMPLE_S = 5.0


def output(*argv: str) -> str:
    return subprocess.run(argv, capture_output=True, text=True, timeout=120).stdout


def last_number(pattern: str, text: str) -> float | None:
    found = re.findall(pattern, text)
    return float(found[-1]) if found else None


def other_containers() -> list[str] | None:
    """Running containers that are not from a Weave run or grading. None: Docker does not answer."""
    done = subprocess.run(
        ["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=120
    )
    if done.returncode != 0:
        return None
    return sorted(n for n in done.stdout.split() if not n.startswith(("weave-", "wgrade")))


def reading() -> dict[str, Any]:
    return {
        "idle_percent": last_number(
            r"([\d.]+)% idle", output("top", "-l", "2", "-n", "0", "-s", "10")
        ),
        "free_memory_percent": last_number(
            r"free percentage: (\d+)%", output("memory_pressure", "-Q")
        ),
        "on_mains": "AC Power" in output("pmset", "-g", "batt"),
        "low_power_mode": last_number(r"lowpowermode\s+(\d)", output("pmset", "-g")) == 1,
        "backup_running": "Running = 1" in output("tmutil", "status"),
        "containers": other_containers(),
    }


def problems(now: dict[str, Any], expected: list[str] | None) -> list[str]:
    """Why the machine is not ready. ``expected``: containers at the first run, if there was one."""
    found = []
    idle, free = now["idle_percent"], now["free_memory_percent"]
    if idle is None or idle < MIN_IDLE_PERCENT:
        found.append(f"processor idle {idle}%, needs {MIN_IDLE_PERCENT:g}%")
    if free is None or free < MIN_FREE_MEMORY_PERCENT:
        found.append(f"free memory {free}%, needs {MIN_FREE_MEMORY_PERCENT}%")
    if not now["on_mains"]:
        found.append("not on mains power")
    if now["low_power_mode"]:
        found.append("low power mode is on")
    if now["backup_running"]:
        found.append("a Time Machine backup is running")
    if now["containers"] is None:
        found.append("Docker does not answer")
    elif expected is not None and now["containers"] != expected:
        found.append(f"other containers changed: now {now['containers']}, first run {expected}")
    return found


def append(log: Path, record: dict[str, Any]) -> None:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": datetime.now(UTC).isoformat(), **record}) + "\n")


def first_containers(log: Path) -> list[str] | None:
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    ready = [r for r in map(json.loads, lines) if r["kind"] == "ready"]
    return ready[0]["containers"] if ready else None


def wait(log: Path) -> int:
    start, quiet, shown = time.monotonic(), 0, ""
    expected = first_containers(log)
    while quiet < QUIET_CHECKS:
        now = reading()
        found = problems(now, expected)
        quiet = 0 if found else quiet + 1
        if found and "; ".join(found) != shown:
            shown = "; ".join(found)
            print(f"waiting for a quiet machine: {shown}", file=sys.stderr)
        if found and time.monotonic() - start > GIVE_UP_S:
            append(log, {"kind": "gave_up", "problems": found, **now})
            print("gave up after 30 minutes; nothing was started", file=sys.stderr)
            return 1
    append(log, {"kind": "ready", "waited_s": round(time.monotonic() - start), **now})
    return 0


def watch(log: Path) -> None:
    """``stall_s`` is how much longer than asked a sleep took. The wall clock is used because the
    monotonic clock of macOS stops while the machine sleeps."""
    while True:
        before = time.time()
        time.sleep(SAMPLE_S)
        stall = time.time() - before - SAMPLE_S
        swapouts = last_number(r"Swapouts:\s+(\d+)", output("vm_stat"))
        append(log, {"kind": "sample", "stall_s": round(stall, 2), "swapouts": swapouts})


if __name__ == "__main__":
    command, path = sys.argv[1], Path(sys.argv[2])
    if command == "wait":
        sys.exit(wait(path))
    watch(path)
