#!/usr/bin/env python3
"""Report download and checkpoint events from an experiment script."""
import argparse
import json
import os
from pathlib import Path
import signal


def console_path(parser, name):
    value = os.environ.get(name)
    if not value:
        parser.error(f"{name} is unavailable. Run this script from the task console.")
    return Path(value)


def atomic_write(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(value, encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="event", required=True)
    commands.add_parser("download-ready").add_argument("--resume-command", help="控制台重启后可直接进入下载后阶段的命令")
    commands.add_parser("save-capability").add_argument("description")
    commands.add_parser("saved").add_argument("resume_command")
    commands.add_parser("save-failed").add_argument("error")
    args = parser.parse_args()
    if args.event == "download-ready":
        if os.environ.get("TASK_CONSOLE_PHASE") != "download":
            parser.error("Task was not started in the download slot.")
        marker = console_path(parser, "TASK_CONSOLE_DOWNLOAD_READY")
        if args.resume_command is not None:
            if not args.resume_command.strip():parser.error("恢复命令不能为空")
            if marker.exists():parser.error("下载交接已提交")
            atomic_write(marker, json.dumps({"resume_command": args.resume_command.strip()}, ensure_ascii=False))
        else:
            marker.touch(exist_ok=False)
        os.killpg(os.getpgrp(), signal.SIGSTOP)
    elif args.event == "save-capability":
        atomic_write(console_path(parser, "TASK_CONSOLE_SAVE_CAPABILITY"), args.description)
    else:
        result = ({"ok": True, "resume_command": args.resume_command}
                  if args.event == "saved" else {"ok": False, "error": args.error})
        atomic_write(console_path(parser, "TASK_CONSOLE_SAVE_RESULT"),
                     json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
