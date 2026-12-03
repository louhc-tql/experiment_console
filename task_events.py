#!/usr/bin/env python3
"""Read or wait for durable task events from the experiment console."""
import argparse
import fcntl
import hashlib
import os
import re
import shlex
import tempfile
import sys
from urllib.error import HTTPError
from pathlib import Path
import json
import math
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from experiment_files import TASK_ID, atomic_create, read_object, require_available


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


def receipt_metadata(receipt):
    """Read structured fields, or parse only the existing wait command's metadata."""
    task_id = receipt.get("task_id")
    if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
        raise ValueError("回执没有有效的任务 ID")
    if "port" in receipt:
        port, session = receipt["port"], receipt.get("session_id", "")
        if type(port) is not int or not 1 <= port <= 65535 or not isinstance(session, str):
            raise ValueError("回执端口或会话字段无效")
        return task_id, port, session
    command = receipt.get("wait_command")
    if command is None:
        return task_id, None, None
    if not isinstance(command, str):
        raise ValueError("旧回执 wait_command 格式无效")
    argv = shlex.split(command)
    if (len(argv) != 10 or Path(argv[1]).name != "task_events.py" or argv[2] != "--port"
            or argv[4] != "--session-id" or argv[6] != "--wait" or not argv[7].isdigit()
            or argv[8] != "--" or argv[9] != task_id):
        raise ValueError("旧回执 wait_command 格式无效；只支持原客户端生成的字段")
    if not argv[3].isdigit() or not 1 <= int(argv[3]) <= 65535:
        raise ValueError("旧回执端口无效")
    return task_id, int(argv[3]), argv[5]


def task_status(port, task_id):
    query = urlencode({"task_id": task_id})
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/task-status?{query}", timeout=5) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code != 404:
            raise
        raise ValueError("控制台未提供单任务状态接口，请确认端口并加载新版服务") from error


TERMINAL = {"completed", "failed", "cancelled"}


def matching_event(value, task_id):
    events = [row for row in value.get("events", [])
              if row.get("task_id") == task_id and row.get("status") in TERMINAL]
    return max(events, key=lambda row: row["event_id"]) if events else None


def acknowledge(port, task_id, cursor, session):
    result = {"cursor": subscription_cursor(port, task_id, cursor, session)}
    if cursor > 0:
        try:
            console_event_request(port, "/api/task-events/ack", 5,
                                  json.dumps(dict(task_id=task_id, cursor=cursor)).encode())
        except (OSError, ValueError, KeyError) as error:
            print(f"本地 ACK 已保存，Windows 清除请求未确认，可重试同一 ACK：{error}", file=sys.stderr)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_id", nargs="*")
    parser.add_argument("--port", type=int)
    parser.add_argument("--receipt", type=Path, help="从入队回执读取任务、端口与订阅会话")
    parser.add_argument("--experiment-dir", type=Path, help="使用目录中的 console-receipt.json / console-event.json")
    parser.add_argument("--save", type=Path, help="保存包含目标终态的事件原包，不覆盖已有文件")
    parser.add_argument("--ack-event", type=Path, help="显式确认已保存事件文件中的目标终态")
    parser.add_argument("--ack-saved", action="store_true", help="确认 --experiment-dir 中已保存的终态")
    parser.add_argument("--status", action="store_true", help="查询单任务当前所在位置")
    parser.add_argument("--expect-status", choices=sorted(TERMINAL), help="终态不同返回 2，未收到终态返回 3")
    parser.add_argument("--after", type=int)
    parser.add_argument("--subscribe", action="store_true", help="登记已有任务，随后读取其事件")
    parser.add_argument("--ack", type=int, metavar="CURSOR")
    parser.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                        help="总等待秒数，0 表示立即读取")
    parser.add_argument("--session-id")
    args = parser.parse_args()
    if args.wait < 0:
        parser.error("--wait must be nonnegative")
    try:
        if args.experiment_dir:
            args.receipt = args.receipt or args.experiment_dir / "console-receipt.json"
            if args.ack_saved:
                if args.ack_event is not None:
                    parser.error("--ack-saved 与 --ack-event 不能同时使用")
                args.ack_event = args.experiment_dir / "console-event.json"
            elif not args.status and args.ack is None and args.ack_event is None:
                args.save = args.save or args.experiment_dir / "console-event.json"
        elif args.ack_saved:
            parser.error("--ack-saved requires --experiment-dir")
        if args.receipt:
            if args.task_id:
                parser.error("--receipt 与手工任务 ID 不能同时使用")
            task, port, session = receipt_metadata(read_object(args.receipt))
            if args.port is not None and port is not None and args.port != port:
                parser.error("--port 与回执中的控制台端口不匹配")
            if args.session_id is not None and session is not None and args.session_id != session:
                parser.error("--session-id 与回执中的订阅会话不匹配")
            args.task_id = [task]
            args.port = args.port if args.port is not None else port
            args.session_id = args.session_id if args.session_id is not None else session
            if args.port is None:
                parser.error("该旧回执未记录端口，须显式提供 --port")
        if not args.task_id:
            parser.error("需要任务 ID 或 --receipt")
        if args.port is None:
            args.port = 8862
        if args.session_id is None:
            args.session_id = os.environ.get("CODEX_THREAD_ID")
        if not 1 <= args.port <= 65535 or any(not TASK_ID.fullmatch(task) for task in args.task_id):
            parser.error("端口或任务 ID 无效")
        if (args.save or args.ack_event or args.expect_status or args.status) and len(args.task_id) != 1:
            parser.error("保存、事件确认、终态判定或状态查询须指定一个任务")
        if args.status:
            if args.save or args.ack_event or args.ack is not None or args.subscribe or args.wait or args.after is not None or args.expect_status:
                parser.error("--status 是独立查询")
            result = task_status(args.port, args.task_id[0])
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["location"] != "not_found" else 3
        if args.ack_event:
            if args.ack is not None or args.save or args.subscribe or args.wait or args.after is not None or args.expect_status:
                parser.error("--ack-event 是独立操作")
            event = matching_event(read_object(args.ack_event), args.task_id[0])
            if not event:
                raise ValueError("保存文件没有对应任务的终态")
            args.ack = event["event_id"]
            if type(args.ack) is not int or args.ack <= 0:
                raise ValueError("终态事件 ID 无效")
            subscribe(args.port, args.task_id[0], args.session_id)
        if args.subscribe:
            if args.ack is not None:
                parser.error("--subscribe and --ack are separate operations")
            for task_id in args.task_id:
                subscribe(args.port, task_id, args.session_id)
        if args.ack is not None:
            if (len(args.task_id) != 1 or args.ack < 0 or args.after is not None
                    or args.wait or args.save or args.expect_status):
                parser.error("--ack requires one task ID and a nonnegative cursor")
            result = acknowledge(args.port, args.task_id[0], args.ack, args.session_id)
        else:
            after = args.after
            if after is None and len(args.task_id) == 1:
                try:
                    after = subscription_cursor(args.port, args.task_id[0], session_id=args.session_id)
                except FileNotFoundError:
                    pass
            if args.save and args.save.is_file() and not args.save.is_symlink():
                result = read_object(args.save)
                if not matching_event(result, args.task_id[0]):
                    raise ValueError(f"已有文件不含对应任务的终态，未覆盖：{args.save}")
            else:
                if args.save:
                    require_available(args.save)
                result = wait_for_events(args.port, args.task_id, after or 0, args.wait)
                if args.save and matching_event(result, args.task_id[0]):
                    atomic_create(args.save, result)
        print(json.dumps(result, ensure_ascii=False))
        if args.expect_status:
            event = matching_event(result, args.task_id[0])
            return (0 if event["status"] == args.expect_status else 2) if event else 3
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
