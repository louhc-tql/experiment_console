#!/usr/bin/env python3
"""Read or wait for durable task events from the experiment console."""
import argparse
import fcntl
import hashlib
import os
import re
import tempfile
import sys
from urllib.error import HTTPError
from pathlib import Path
import json
import math
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def subscription_directory(port, session_id=None):
    directory = Path.home() / ".local/state/experiment-console/subscriptions" / str(port)
    if session_id:
        directory = directory / "sessions" / hashlib.sha256(session_id.encode()).hexdigest()
    return directory


def subscription_path(port, task_id, session_id=None):
    if not 1 <= port <= 65535 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", task_id):
        raise ValueError("Invalid subscription port or task ID")
    directory = subscription_directory(port, session_id)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory / task_id


def subscribe(port, task_id, session_id=None):
    subscription_path(port, task_id, session_id).touch(mode=0o600, exist_ok=True)


def subscription_cursor(port, task_id, ack=None, session_id=None):
    path = subscription_path(port, task_id, session_id)
    with path.open("r+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX if ack is not None else fcntl.LOCK_SH)
        cursor = int(stream.read().strip() or "0")
        if ack is not None and ack > cursor:
            stream.seek(0)
            stream.write(str(ack))
            stream.truncate()
            stream.flush()
            return ack
        return cursor


def token_path(port):
    return Path.home() / ".cache/experiment-console" / f"token-{port}"


def cache_token(port, token):
    cache = token_path(port)
    cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=cache.parent, delete=False) as stream:
        stream.write(token)
    os.replace(stream.name, cache)


def console_event_request(port, path, timeout, payload=None):
    base = f"http://127.0.0.1:{port}"
    try:
        token = token_path(port).read_text().strip()
    except FileNotFoundError:
        token = ""
    for attempt in range(2):
        if not token:
            with urlopen(base + "/api/client", timeout=5) as response:
                token = json.load(response)["token"]
            try:
                cache_token(port, token)
            except OSError:
                pass
        request = Request(base + path, data=payload, headers={
            "X-Console-Token": token, "Content-Type": "application/json"
        })
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code != 403 or attempt:
                raise
            token = ""


def read_events(port, task_ids, after=0, wait=0):
    query = urlencode(dict(task_id=task_ids, after=after, wait=wait), doseq=True)
    return console_event_request(port, "/api/task-events?" + query, wait + 5)


def wait_for_events(port, task_ids, after, seconds):
    """Keep HTTP renewal timeouts inside one client invocation."""
    if seconds <= 30:
        return read_events(port, task_ids, after, seconds)
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"events": [], "cursor": after}
        result = read_events(port, task_ids, after, min(30, math.ceil(remaining)))
        if result["events"]:
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", nargs="+")
    parser.add_argument("--port", type=int, default=8862)
    parser.add_argument("--after", type=int)
    parser.add_argument("--subscribe", action="store_true", help="登记已有任务，随后读取其事件")
    parser.add_argument("--ack", type=int, metavar="CURSOR")
    parser.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                        help="总等待秒数，0 表示立即读取")
    parser.add_argument("--session-id", default=os.environ.get("CODEX_THREAD_ID"))
    args = parser.parse_args()
    if args.wait < 0:
        parser.error("--wait must be nonnegative")
    try:
        if args.subscribe:
            if args.ack is not None:
                parser.error("--subscribe and --ack are separate operations")
            for task_id in args.task_id:
                subscribe(args.port, task_id, args.session_id)
        if args.ack is not None:
            if len(args.task_id) != 1 or args.ack < 0 or args.after is not None or args.wait:
                parser.error("--ack requires one task ID and a nonnegative cursor")
            result = {"cursor": subscription_cursor(args.port, args.task_id[0], args.ack, args.session_id)}
            if args.ack > 0:
                try:
                    console_event_request(args.port, "/api/task-events/ack", 5,
                                          json.dumps(dict(task_id=args.task_id[0], cursor=args.ack)).encode())
                except (OSError, ValueError, KeyError) as error:
                    print(f"本地 ACK 已保存，Windows 清除请求未确认，可重试同一 ACK：{error}", file=sys.stderr)
        else:
            after = args.after
            if after is None and len(args.task_id) == 1:
                try:
                    after = subscription_cursor(args.port, args.task_id[0], session_id=args.session_id)
                except FileNotFoundError:
                    pass
            result = wait_for_events(args.port, args.task_id, after or 0, args.wait)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
