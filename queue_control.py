#!/usr/bin/env python3
"""Query, pause or resume the global main-task queue."""
import argparse
import json
import os

from enqueue_experiment import parse_resume_time
from experiment_files import add_connection_options, resolve_port
from notification_routing import codex_thread_uri
from queue_resume import GPU_MODES, validate_condition
from task_events import console_event_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_connection_options(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("resume")
    for command in ("pause", "update"):
        flags = commands.add_parser(command)
        flags.add_argument("--mode", choices=("manual", "time", "gpu_idle", "gpu_memory"), default="manual")
        flags.add_argument("--at", help="ISO 8601 时间，省略时区时使用本机时区")
        flags.add_argument("--gpu", type=int)
        flags.add_argument("--duration", type=float, default=15)
        flags.add_argument("--minimum-mib", type=int)
    args = parser.parse_args()

    def request(path, data=None):
        payload = json.dumps(data, allow_nan=False).encode() if data is not None else None
        return console_event_request(args.port, path, 5, payload)

    try:
        args.port = resolve_port(args.port, args.config)
        if args.command == "status":
            result = request("/api/queue-resume")
        elif args.command == "resume":
            result = request("/api/action", {"action": "queue_pause", "value": False})
        else:
            condition = {"mode": args.mode}
            if args.mode == "time" and args.at:
                condition["at"] = parse_resume_time(args.at)
            elif args.mode in GPU_MODES:
                condition.update(gpu=args.gpu, duration=args.duration, minimum_mib=args.minimum_mib)
            condition = validate_condition(condition)
            if args.command == "pause":
                data = dict(action="queue_pause", value=True, condition=condition)
                # Older servers accept queue_pause but ignore its condition.
                request("/api/queue-resume")
            else:
                status = request("/api/queue-resume")
                if not status["paused"] or not status["pause"]:
                    raise ValueError("主队列当前未暂停")
                pause = status["pause"]
                data = dict(action="set_queue_resume", pause_id=pause["id"],
                            version=pause["version"], condition=condition)
            thread = os.environ.get("CODEX_THREAD_ID")
            if thread:
                try:
                    codex_thread_uri(thread)
                except ValueError:
                    pass
                else:
                    data["codex_thread_id"] = thread
            result = request("/api/action", data)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, KeyError, ValueError, OverflowError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
