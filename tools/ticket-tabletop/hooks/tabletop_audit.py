from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True


def summarize(tool_name: str, tool_input: dict) -> str:
    if not isinstance(tool_input, dict):
        return ""
    if tool_name in ("Write", "Edit"):
        body = tool_input.get("content") if tool_name == "Write" else tool_input.get("new_string")
        return f"{tool_input.get('file_path')} chars={len(body) if isinstance(body, str) else 0}"[:300]
    if tool_name == "MultiEdit":
        edits = tool_input.get("edits")
        n = sum(len(e.get("new_string", "")) for e in edits
                if isinstance(e, dict) and isinstance(e.get("new_string"), str)) if isinstance(edits, list) else 0
        return f"{tool_input.get('file_path')} chars={n}"[:300]
    if tool_name == "NotebookEdit":
        body = tool_input.get("new_source")
        return f"{tool_input.get('notebook_path')} chars={len(body) if isinstance(body, str) else 0}"[:300]
    if tool_name == "Bash":
        return str(tool_input.get("command", ""))[:300]
    if tool_name == "Agent":
        return f"{tool_input.get('subagent_type')} {str(tool_input.get('prompt', ''))[:80]}"[:300]
    return json.dumps(tool_input, sort_keys=True)[:300]


def _status(response) -> str:
    if isinstance(response, dict) and (response.get("is_error") or "error" in response):
        return "error"
    return "ok"


def run(control: Path, stdin_text: str) -> None:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scripts"))
    from tabletop_lib import chain_append

    event = json.loads(stdin_text)
    tool = event["tool_name"]
    chain_append(Path(control) / "audit.jsonl", {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": tool,
        "agent_id": event.get("agent_id"),
        "agent_type": event.get("agent_type"),
        "input_summary": summarize(tool, event.get("tool_input") or {}),
        "status": _status(event.get("tool_response")),
    })


def main() -> None:
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--control", required=True)
        args = parser.parse_args()
        run(Path(args.control), sys.stdin.read())
        sys.exit(0)
    except SystemExit as e:
        if e.code == 0:
            raise
        sys.exit(2)
    except BaseException as e:  # fail closed
        print(f"tabletop audit error: {e!r}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
