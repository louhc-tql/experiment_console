#!/usr/bin/env python3
"""Submit one console launch block from stdin and print its receipt."""
import argparse
from datetime import datetime
import json
import os
import re
import shlex
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from notification_routing import codex_thread_uri
from task_events import cache_token, subscribe

METADATA = re.compile(r"^\s*#\s*(task|cwd|stderr)\s*[:：=]\s*(.*)$", re.I)
FIELDS = {"task": "name", "cwd": "cwd", "stderr": "stderr"}


def parse_block(block):
    lines = iter(block.strip().splitlines())
    payload = {"action": "submit"}
    for line in lines:
        match = METADATA.fullmatch(line)
        if not match:
            payload["command"] = "\n".join([line, *lines])
            if any(item.strip() and not item.lstrip().startswith("#")
                   for item in payload["command"].splitlines()):
                return payload
            break
        payload[FIELDS[match[1].lower()]] = match[2].strip()
    raise ValueError("启动块缺少实验命令")


def parse_resume_time(iso_time):
    if len(iso_time) <= 10:
        raise ValueError("需要日期和时间")
    if iso_time.endswith("Z"):
        iso_time = iso_time[:-1] + "+00:00"
    return datetime.fromisoformat(iso_time).timestamp()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7862)
    parser.add_argument("--pause-on-failure", action="store_true")
    parser.add_argument("--background", action="store_true",
                        help="仅空闲时运行，普通任务到来时经保存协议让出主槽")
    parser.add_argument("--maintenance", action="store_true",
                        help="维护任务：成功后清理控制台记录，异常时保留")
    parser.add_argument("--no-subscribe", action="store_true", help="不登记本地任务通知订阅")
    parser.add_argument("--session-id", default=os.environ.get("CODEX_THREAD_ID"),
                        help="隔离订阅游标，默认读取 CODEX_THREAD_ID")
    parser.add_argument("--codex-thread-id", help="网页与 Windows Codex 跳转目标，默认使用外层会话")
    parser.add_argument("--reservation-token", help="控制台返回的实验编号领号凭证")
    parser.add_argument("--paused", action="store_true", help="入队时暂停此任务")
    parser.add_argument("--resume-at", metavar="ISO_TIME",
                        help="按 ISO 8601 时间恢复排队，省略时区时使用本机时区，并隐含 --paused")
    args = parser.parse_args()
    resume_at = None
    if args.resume_at is not None:
        try:
            resume_at = parse_resume_time(args.resume_at)
        except (ValueError, OverflowError, OSError):
            parser.error("--resume-at 须使用包含日期和时间的 ISO 8601 格式")
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1 到 65535 之间")
    try:
        payload = parse_block(sys.stdin.read())
        if args.codex_thread_id is not None:
            codex_thread_uri(args.codex_thread_id)
            payload["codex_thread_id"] = args.codex_thread_id
        else:
            for variable in ("CODEX_SESSION_ID", "CODEX_THREAD_ID"):
                thread_id = os.environ.get(variable)
                try:
                    codex_thread_uri(thread_id)
                except ValueError:
                    continue
                payload["codex_thread_id"] = thread_id
                break
    except ValueError as error:
        parser.error(str(error))

    base = f"http://127.0.0.1:{args.port}"
    payload["pause_on_failure"] = args.pause_on_failure
    payload["background"] = args.background
    payload["maintenance"] = args.maintenance
    if args.paused or resume_at is not None:
        payload.update(queue_held=True, queue_resume_at=resume_at)
    if args.reservation_token:
        payload["reservation_token"] = args.reservation_token
    try:
        with urlopen(base + "/api/state?view=client", timeout=5) as response:
            state = json.load(response)
            token = state["token"]
            if payload.get("queue_held") and state.get("queue_hold_supported") is not True:
                print("未提交任务：控制台尚不支持单任务暂停。", file=sys.stderr)
                return 1
            if args.reservation_token and state.get("experiment_numbers_supported") is not True:
                print("未提交任务：控制台尚未加载实验领号支持。", file=sys.stderr)
                return 1
            if args.maintenance and state.get("maintenance_supported") is not True:
                print("未提交任务：控制台尚未加载维护任务清理支持，请先安全重启。", file=sys.stderr)
                return 1
            if args.background and state.get("background_supported") is not True:
                print("未提交任务：控制台尚不支持空闲任务，请先升级并安全重启。", file=sys.stderr)
                return 1
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"未提交任务，无法读取控制台令牌：{error}", file=sys.stderr)
        return 1

    request = Request(
        base + "/api/action",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Console-Token": token},
    )
    try:
        with urlopen(request, timeout=5) as response:
            receipt = json.load(response)
        if receipt.get("ok") is not True:
            raise ValueError("控制台未确认提交")
    except HTTPError as error:
        print(f"控制台拒绝请求（HTTP {error.code}）。", file=sys.stderr)
        return 1
    except (URLError, OSError, ValueError, AttributeError) as error:
        print(f"提交结果未知，请在控制台核对后再重试：{error}", file=sys.stderr)
        return 1

    if not args.no_subscribe and receipt.get("task_id"):
        try:
            cache_token(args.port, token)
        except OSError as error:
            print(f"任务已入队，令牌缓存写入失败：{error}", file=sys.stderr)
        try:
            subscribe(args.port, receipt["task_id"], args.session_id)
        except (OSError, ValueError) as error:
            print(f"任务已入队，订阅登记失败：{error}", file=sys.stderr)
        else:
            if not args.maintenance:
                receipt["wait_command"] = shlex.join([
                    sys.executable, str(Path(__file__).resolve().with_name("task_events.py")),
                    "--port", str(args.port), "--session-id", args.session_id or "",
                    "--wait", "30", "--", receipt["task_id"],
                ])
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
