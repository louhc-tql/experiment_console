#!/usr/bin/env python3
"""Submit a launch block from stdin or a file and optionally save its receipt."""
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

from experiment_files import (
    TASK_ID, add_connection_options, atomic_create, digest, read_object, require_available,
    resolve_port, title_number,
)
from notification_routing import codex_thread_uri
from task_events import cache_token, console_event_request, subscribe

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


def verify_reservation(port, proof):
    result = console_event_request(port, "/api/experiment-numbers/verify", 5, json.dumps({
        "number": proof["number"], "reservation_token": proof["reservation_token"],
    }).encode())
    if not isinstance(result, dict) or result.get("ok") is not True or result.get("number") != proof["number"]:
        raise ValueError("领号凭证核验失败")
    task_id = result.get("task_id")
    if task_id is not None and (not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id)):
        raise ValueError("控制台返回无效任务 ID")
    return task_id


def verify_bound_task(base, task_id, payload):
    with urlopen(base + "/api/state", timeout=5) as response:
        state = json.load(response)
    rows = [*(state.get("active") or {}).values(), *state.get("queue", []),
            *state.get("downloads", []), *state.get("history", [])]
    task = next((row for row in rows if row and row.get("id") == task_id), None)
    if (task is None or task.get("name") != payload["name"]
            or task.get("command") != payload["command"].strip()
            or ("cwd" in payload and task.get("cwd") != str(Path(payload["cwd"]).expanduser().resolve()))):
        raise ValueError(f"编号已绑定任务 {task_id}，启动块匹配情况无法确认，请核对控制台")


def submission_fingerprint(port, payload):
    fields = {key: value for key, value in payload.items() if key not in ("reservation_token", "codex_thread_id")}
    return digest({"port": port, "payload": fields})


def saved_receipt(path, port, fingerprint):
    if path.is_file() and not path.is_symlink():
        old = read_object(path)
        if old.get("submission_sha256") == fingerprint and old.get("port") == port:
            if not isinstance(old.get("task_id"), str) or not TASK_ID.fullmatch(old["task_id"]):
                raise ValueError("既有回执没有有效任务 ID")
            return old
    require_available(path)
    return None


def submission_file(path, port, payload, args, proof, base, fingerprint):
    pending = path.with_name(path.name + ".pending")
    if old := saved_receipt(path, port, fingerprint):
        return pending, old, None
    if pending.is_file() and not pending.is_symlink():
        intent = read_object(pending)
        if intent.get("submission_sha256") != fingerprint:
            raise ValueError(f"未确认的提交与本次启动块不同：{pending}")
        task_id = verify_reservation(port, proof) if proof else None
        if not task_id:
            raise ValueError(f"先前提交结果未知，未再次发送。请先核对控制台：{pending}")
        verify_bound_task(base, task_id, payload)
        args.session_id = intent["session_id"]
        args.no_subscribe = intent["no_subscribe"]
        return pending, None, task_id
    require_available(pending)
    if proof and (task_id := verify_reservation(port, proof)):
        raise ValueError(f"编号已绑定任务 {task_id}。请使用该任务的原回执，或核对控制台")
    atomic_create(pending, {"submission_sha256": fingerprint, "port": port,
                            "name": payload.get("name"), "session_id": args.session_id,
                            "no_subscribe": args.no_subscribe})
    return pending, None, None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_connection_options(parser)
    parser.add_argument("--file", type=Path, help="从文件读取启动块，默认读取 stdin")
    parser.add_argument("--experiment-dir", type=Path, help="默认使用目录中的 launch.sh、reservation.json 与 console-receipt.json")
    parser.add_argument("--receipt", type=Path, help="保存回执，已有文件不会被覆盖")
    parser.add_argument("--pause-on-failure", action="store_true")
    parser.add_argument("--background", action="store_true",
                        help="仅空闲时运行，普通任务到来时经保存协议让出主槽")
    parser.add_argument("--maintenance", action="store_true",
                        help="维护任务：成功后清理控制台记录，异常时保留")
    parser.add_argument("--no-subscribe", action="store_true", help="不登记本地任务通知订阅")
    parser.add_argument("--session-id", default=os.environ.get("CODEX_THREAD_ID"),
                        help="隔离订阅游标，默认读取 CODEX_THREAD_ID")
    parser.add_argument("--codex-thread-id", help="网页与 Windows Codex 跳转目标，默认使用外层会话")
    reservations = parser.add_mutually_exclusive_group()
    reservations.add_argument("--reservation-token", help="控制台返回的实验编号领号凭证")
    reservations.add_argument("--reservation-file", type=Path, help="从私有 JSON 文件读取领号凭证")
    parser.add_argument("--paused", action="store_true", help="入队时暂停此任务")
    parser.add_argument("--resume-at", metavar="ISO_TIME",
                        help="按 ISO 8601 时间恢复排队，省略时区时使用本机时区，并隐含 --paused")
    args = parser.parse_args()
    if args.experiment_dir is not None:
        args.file = args.file or args.experiment_dir / "launch.sh"
        args.receipt = args.receipt or args.experiment_dir / "console-receipt.json"
        if args.reservation_token is None:
            args.reservation_file = args.reservation_file or args.experiment_dir / "reservation.json"
    if args.reservation_file and not args.receipt:
        parser.error("--reservation-file 须配合 --receipt，或使用 --experiment-dir")
    resume_at = None
    if args.resume_at is not None:
        try:
            resume_at = parse_resume_time(args.resume_at)
        except (ValueError, OverflowError, OSError):
            parser.error("--resume-at 须使用包含日期和时间的 ISO 8601 格式")
    proof = None
    receipt_port = None
    if args.receipt and args.receipt.is_file() and not args.receipt.is_symlink():
        try:
            receipt_port = read_object(args.receipt).get("port")
        except (OSError, ValueError) as error:
            parser.exit(1, f"未发送提交：{error}\n")
    try:
        payload = parse_block(args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read())
        if args.reservation_file:
            proof = read_object(args.reservation_file)
            if (not isinstance(proof.get("number"), str) or proof["number"] != title_number(payload.get("name", ""))
                    or not isinstance(proof.get("reservation_token"), str) or not proof["reservation_token"]):
                raise ValueError("领号文件无效，或编号与启动块的 # task 标题不匹配")
            args.reservation_token = proof["reservation_token"]
        args.port = resolve_port(args.port, args.config, (proof or {}).get("port"), receipt_port)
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
    except (OSError, ValueError) as error:
        parser.error(str(error))

    base = f"http://127.0.0.1:{args.port}"
    payload["pause_on_failure"] = args.pause_on_failure
    payload["background"] = args.background
    payload["maintenance"] = args.maintenance
    if args.paused or resume_at is not None:
        payload.update(queue_held=True, queue_resume_at=resume_at)
    if args.reservation_token:
        payload["reservation_token"] = args.reservation_token
    fingerprint = None
    if args.receipt:
        fingerprint = submission_fingerprint(args.port, payload)
        try:
            old = saved_receipt(args.receipt, args.port, fingerprint)
        except (OSError, ValueError) as error:
            print(f"未发送提交：{error}", file=sys.stderr)
            return 1
        if old is not None:
            print(json.dumps(old, ensure_ascii=False))
            return 0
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

    pending, bound_id = None, None
    if args.receipt:
        file_proof = proof
        if file_proof is None and args.reservation_token and (number := title_number(payload.get("name", ""))):
            file_proof = {"number": number, "reservation_token": args.reservation_token}
        try:
            pending, old, bound_id = submission_file(args.receipt, args.port, payload, args, file_proof, base, fingerprint)
        except (HTTPError, OSError, ValueError, KeyError) as error:
            print(f"未发送提交：{error}", file=sys.stderr)
            return 1
        if old is not None:
            print(json.dumps(old, ensure_ascii=False))
            return 0

    try:
        if bound_id is None:
            request = Request(base + "/api/action", data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                              headers={"Content-Type": "application/json", "X-Console-Token": token})
            with urlopen(request, timeout=5) as response:
                reply = json.load(response)
        else:
            reply = {"ok": True, "task_id": bound_id}
        if reply.get("ok") is not True or (args.receipt and (
                not isinstance(reply.get("task_id"), str) or not TASK_ID.fullmatch(reply["task_id"]))):
            raise ValueError("控制台未确认提交")
    except HTTPError as error:
        if pending is not None and error.code in (403, 404):
            pending.unlink(missing_ok=True)
        print(f"控制台拒绝请求（HTTP {error.code}）。", file=sys.stderr)
        return 1
    except (URLError, OSError, ValueError, AttributeError) as error:
        print(f"提交结果未知，请在控制台核对后再重试：{error}", file=sys.stderr)
        return 1

    receipt = {"ok": True}
    if reply.get("task_id"):
        receipt["task_id"] = reply["task_id"]
    if args.receipt:
        receipt.update(port=args.port, session_id=args.session_id or "", submitted_title=payload.get("name"),
                       submission_sha256=fingerprint, maintenance=args.maintenance)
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
    if args.receipt:
        try:
            atomic_create(args.receipt, receipt)
            pending.unlink(missing_ok=True)
        except OSError as error:
            print(f"任务已入队（{receipt['task_id']}），回执写入失败。请保留提交意图：{error}", file=sys.stderr)
            return 1
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
