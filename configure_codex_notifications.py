#!/usr/bin/env python3
"""Install or update the experiment notification hook in Codex hooks.json."""
import argparse
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

MARKER = "Experiment Console task notifications"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7862)
    parser.add_argument("--codex-home", type=Path,
                        default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")
    path = args.codex_home.expanduser() / "hooks.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    original = path.read_text() if path.exists() else ""
    config = json.loads(original) if original else {}
    hook = Path(__file__).resolve().with_name("codex_task_events_hook.py")
    hooks = config.setdefault("hooks", {})
    for event_name in ("SessionStart", "UserPromptSubmit"):
        groups = hooks.setdefault(event_name, [])
        for group in list(groups):
            handlers = group.get("hooks", [])
            remaining = [handler for handler in handlers if handler.get("statusMessage") != MARKER]
            if len(remaining) != len(handlers):
                if remaining:
                    group["hooks"] = remaining
                else:
                    groups.remove(group)
        entry = {"hooks": [{
            "type": "command",
            "command": shlex.join([sys.executable, str(hook), "--port", str(args.port),
                                   "--event", event_name]),
            "timeout": 15,
            "statusMessage": MARKER,
        }]}
        if event_name == "SessionStart":
            entry["matcher"] = "^resume$"
        groups.append(entry)
    updated = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    if updated != original:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
            stream.write(updated)
            temporary = Path(stream.name)
        temporary.replace(path)
    print(path)


if __name__ == "__main__":
    main()
