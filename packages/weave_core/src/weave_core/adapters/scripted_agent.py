"""Deterministic scripted "agent" that runs inside a sandbox. Standard library only.

Usage: python3 scripted_agent.py PROGRAM.json

PROGRAM.json: {"steps": [step, ...]} where each step is one of
  {"message": "text"}
  {"usage": {"input_tokens": int, "output_tokens": int}}
  {"run": "shell command"}               runs in the current directory; emits tool_call/tool_result
  {"write": {"path": "rel/path", "content": "..."}}
  {"sleep": seconds}
  {"exit": code}
Each emitted line on stdout is one JSON object with a "type" field.
"""

import json
import subprocess
import sys
import time
from pathlib import Path

MAX_OUTPUT = 4000


def emit(obj: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main() -> int:
    program = json.loads(Path(sys.argv[1]).read_text())
    for i, step in enumerate(program.get("steps", [])):
        if "message" in step:
            emit({"type": "message", "text": step["message"]})
        elif "usage" in step:
            emit({"type": "usage", **step["usage"]})
        elif "run" in step:
            emit(
                {
                    "type": "tool_call",
                    "id": f"t{i}",
                    "name": "shell",
                    "input": {"command": step["run"]},
                }
            )
            proc = subprocess.run(step["run"], shell=True, capture_output=True, text=True)
            emit(
                {
                    "type": "tool_result",
                    "id": f"t{i}",
                    "exit_code": proc.returncode,
                    "stdout": proc.stdout[-MAX_OUTPUT:],
                    "stderr": proc.stderr[-MAX_OUTPUT:],
                }
            )
        elif "write" in step:
            path, content = step["write"]["path"], step["write"]["content"]
            emit({"type": "tool_call", "id": f"t{i}", "name": "write", "input": {"path": path}})
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
            emit({"type": "tool_result", "id": f"t{i}", "exit_code": 0, "stdout": "", "stderr": ""})
        elif "sleep" in step:
            time.sleep(float(step["sleep"]))
        elif "exit" in step:
            emit({"type": "done", "exit_code": int(step["exit"])})
            return int(step["exit"])
        else:
            emit({"type": "error", "message": f"unknown step {i}: {sorted(step)}"})
            return 2
    emit({"type": "done", "exit_code": 0})
    return 0


if __name__ == "__main__":
    sys.exit(main())
