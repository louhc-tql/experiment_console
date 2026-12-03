#!/usr/bin/env python3
"""Local experiment task console."""
import argparse
from collections import deque
from datetime import datetime, time as daytime
import fcntl
import hashlib
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from send_notification import notification_request
from notification_routing import codex_thread_uri
from codex_session_names import CodexSessionNames
from history_search import SESSION_ID_INDEX, STATUSES as HISTORY_STATUSES, search as search_history, snapshot as history_snapshot
from queue_resume import GPU_MODES, compute_counts, validate_condition
from gpu_conditions import evaluate as evaluate_gpu_condition, read_gpu_sample
from background_policy import main_tasks_ahead, next_main_index, resume_task, should_yield, validate_background
from queue_order import move_pending
from maintenance_policy import validate_maintenance, remember_run, purge_runs
from download_handoff import resume_command as download_resume_command

TOOLS = Path(__file__).resolve().parent
TAIL = 4096
SAMPLE_SECONDS = 5
HISTORY_SECONDS = 60 * 60
DOWNLOAD_START = re.compile(r"^\s*#\s*(?:phase\s*[:=]\s*download|download(?:\s*[:=]\s*(?:first|true))?|以下载阶段开始)\s*$", re.I)
LABELS = {
    "completed": "已完成", "failed": "失败", "cancelled": "已取消",
    "saved": "已保存·待恢复", "reviewed": "已审阅",
}


def read_tail(path):
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - TAIL))
            return stream.read(TAIL).decode("utf-8", errors="ignore")
    except FileNotFoundError:
        return ""


ANSI_ESCAPE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
TQDM_LINE = re.compile(rb"\d{1,3}%\|.*\|.*\[[^\r\n]*")
TQDM_RATE = re.compile(rb"\d+(?:\.\d+)?[A-Za-z]*it\s*\[[^\r\n]*")


def clean_stderr_line(line):
    line = ANSI_ESCAPE.sub(b"", line)
    if TQDM_LINE.search(line) or TQDM_RATE.search(line):
        return b""
    return line


def web_stderr(text):
    lines = re.split(rb"[\r\n]", text.encode("utf-8"))
    return b"\n".join(clean for line in lines
                      if (clean := clean_stderr_line(line)).strip()).decode("utf-8")


def cpu_ticks():
    with open("/proc/stat") as stream:
        ticks = list(map(int, stream.readline().split()[1:9]))
    return sum(ticks), ticks[3], ticks[4]


def pressure_totals(directory=Path("/proc/pressure")):
    totals = {}
    for resource in ("cpu", "io", "memory"):
        try:
            lines = (directory / resource).read_text().splitlines()
            fields = next(line.split()[1:] for line in lines if line.startswith("some "))
            total = int(dict(field.split("=", 1) for field in fields)["total"])
        except (OSError, ValueError, KeyError, StopIteration):
            continue
        if total >= 0:
            totals[resource] = total
    return totals


def pressure_percent(previous, current, seconds):
    if seconds <= 0:
        return {}
    return {resource: round(min(100, (value - previous[resource]) / (seconds * 10000)), 2)
            for resource, value in current.items()
            if resource in previous and value >= previous[resource]}


def change_phase(task, phase, at=None):
    at = time.time() if at is None else at
    current = task.pop("phase", None)
    if current:
        seconds = max(0, at - current["since"])
        durations = task.setdefault("phase_seconds", {})
        name = current["name"]
        durations[name] = durations.get(name, 0) + seconds
    if phase:
        task["phase"] = {"name": phase, "since": at}


def record_performance(task, sample, run_dir):
    phase = task.get("phase")
    if not phase or phase["name"] not in {"download", "experiment", "saving"}:
        return
    if phase["since"] > sample["at"]:
        return
    with (run_dir / "performance.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({**sample, "phase": phase["name"]}) + "\n")
    summary = task.setdefault("performance", {}).setdefault(phase["name"], {})
    values = {"cpu": sample["cpu"]}
    values.update({f"psi_{resource}": value for resource, value in sample.get("psi", {}).items()})
    for gpu in sample["gpu"]:
        values[f"gpu{gpu['index']}"] = gpu["usage"]
        values[f"vram{gpu['index']}"] = gpu["used"]
    for name, value in values.items():
        metric = summary.setdefault(name, {"count": 0, "mean": 0, "peak": value})
        metric["count"] += 1
        metric["mean"] += (value - metric["mean"]) / metric["count"]
        metric["peak"] = max(metric["peak"], value)
    return True


class Console:
    def __init__(self, directory, cwd, recipient, shutdown_command=()):
        self.directory = directory
        self.cwd = cwd
        self.recipient = recipient
        self.shutdown_command = list(shutdown_command)
        self.settings_file = directory / "settings.json"
        self.notify_source = os.environ.get("EXPERIMENT_NOTIFY_SOURCE", "")
        self.clear_on_ack = True
        self.title = None
        self.state_revision = 0
        self.history_revision = 0
        self.history_search_rows = ()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lease = (directory / "lock").open("a")
        fcntl.flock(self.lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.state_file = directory / "state.json"
        self.lock = threading.RLock()
        self.event_changed = threading.Condition(self.lock)
        self.stopping = False
        self.shutdown_pending = False
        self.notifying = 0
        self.processes = {}
        self.parked = {}
        self.maintenance_transitions = deque()
        self.queue_resume_progress = {}
        self.queue_resume_tick = None
        self.last_gpu_sample_tick = None
        self.samples = deque(maxlen=HISTORY_SECONDS // SAMPLE_SECONDS)
        self.state = {
            "queue": [], "downloads": [], "history": [], "active": {},
            "paused": False, "auto_shutdown": False,
        }
        if self.state_file.exists():
            self.state.update(json.loads(self.state_file.read_text()))
        self.restore_queue_pause()
        stranded = [task for task in self.state["queue"] if task.get("status") == "waiting"]
        if self.state["active"] or stranded:
            for task in stranded:
                self.capture_download_resume(task)
                self.restore_download_handoff(task)
            for slot, task in self.state["active"].items():
                if slot == "download" and (self.run_dir(task) / "download-ready").is_file():
                    self.capture_download_resume(task)
                    self.restore_download_handoff(task)
                else:
                    task.pop("phase", None)
                    task.update(status="cancelled", ended=time.time(), detail="服务中断，未闭合阶段耗时未知")
                    self.state["history"].insert(0, task)
            self.state["active"].clear()
            if not self.state["paused"]:
                self.pause_queue("控制台重启时检测到中断任务")
        if self.state["history"] or self.state_file.exists():
            self.save()

    def web_settings(self):
        return {
            "title": self.title or "任务控制台",
            "notify_source": self.notify_source,
            "auto_shutdown": self.state["auto_shutdown"],
            "shutdown_command": shlex.join(self.shutdown_command),
            "clear_notifications_on_ack": self.clear_on_ack,
        }

    def apply_settings(self, values, persist=False):
        if not isinstance(values, dict):
            raise ValueError("设置必须是 JSON 对象")
        current = self.web_settings()
        current.update({key: values[key] for key in current if key in values})
        title = current["title"]
        if not isinstance(title, str) or not title.strip() or len(title) > 200 or not title.isprintable():
            raise ValueError("控制台标题须为不超过 200 字符的非空单行文本")
        current["title"] = title.strip()
        source = current["notify_source"]
        command = current["shutdown_command"]
        if not isinstance(source, str) or len(source) > 200 or (source and not source.isprintable()):
            raise ValueError("远程名称须为不超过 200 字符的单行文本")
        if not isinstance(command, str) or len(command) > 4096 or "\x00" in command:
            raise ValueError("无效关机命令")
        argv = shlex.split(command)
        for key in ("auto_shutdown", "clear_notifications_on_ack"):
            if type(current[key]) is not bool:
                raise ValueError("开关设置必须是布尔值")
        if persist:
            config = json.loads(self.settings_file.read_text(encoding="utf-8")) if self.settings_file.exists() else {}
            config.update(current)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.settings_file.parent,
                                             delete=False) as stream:
                temp = Path(stream.name)
                try:
                    json.dump(config, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                    temp.replace(self.settings_file)
                finally:
                    if temp.exists():
                        temp.unlink()
        self.title = current["title"]
        self.notify_source = source
        self.shutdown_command = argv
        self.state["auto_shutdown"] = current["auto_shutdown"]
        self.clear_on_ack = current["clear_notifications_on_ack"]

    def append_event(self, **fields):
        events = self.state.setdefault("task_events", [])
        last = self.state.get("last_event_id", events[-1]["event_id"] if events else 0)
        event = dict(event_id=last + 1, **fields)
        self.state["last_event_id"] = event["event_id"]
        events.append(event)
        return event["event_id"]

    @staticmethod
    def event_offset(events, cursor):
        """Find the first event after a cursor, including gaps from watch retention."""
        low, high = 0, len(events)
        while low < high:
            mid = (low + high) // 2
            if events[mid]["event_id"] <= cursor:
                low = mid + 1
            else:
                high = mid
        return low

    def save(self, state_changed=True):
        history_rows = history_snapshot(self.state["history"])
        if history_rows != self.history_search_rows:
            self.history_search_rows = history_rows
            self.history_revision += 1
        # Persist the agent feed in the same replace as task history, before push/email.
        events = self.state.setdefault("task_events", [])
        seen = {(event["task_id"], event["ended"]) for event in events}
        for task in reversed(self.state["history"]):
            key = (task["id"], task.get("ended"))
            if key in seen or key[1] is None or task["status"] not in {"completed", "failed", "cancelled"}:
                continue
            self.append_event(task_id=task["id"],
                               name=task.get("name") or task["id"], status=task["status"], ended=key[1],
                               started=task.get("started"),
                               exit_code=task.get("exit_code"), run_id=task.get("run_id"),
                               stderr=task.get("stderr"),
                               **({"background": True} if task.get("background") else {}))
            seen.add(key)
        temporary = self.state_file.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(self.state, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(self.state_file)
        if state_changed:
            self.state_revision += 1
        with self.event_changed:
            self.event_changed.notify_all()

    def performance_task_rows(self, cutoff):
        while self.maintenance_transitions and self.maintenance_transitions[0]["ended"] < cutoff:
            self.maintenance_transitions.popleft()
        return [*self.state["history"], *self.state["active"].values(),
                *self.state["queue"], *self.maintenance_transitions,
                *(event for event in self.state.get("task_events", []) if event.get("kind") != "gpu_watch")]

    def performance_ranges(self, now):
        cutoff = now - HISTORY_SECONDS
        active_ids = {task.get("run_id") for task in self.state["active"].values()}
        ranges = {}
        for task in self.performance_task_rows(cutoff):
            start, end = task.get("started"), task.get("ended")
            run_id = task.get("run_id")
            if end is None and run_id in active_ids and run_id is not None:
                end = now
            if (isinstance(start, (int, float)) and isinstance(end, (int, float))
                    and start < end and end >= cutoff and start <= now):
                key = (run_id or task.get("task_id") or task.get("id"), start, end)
                status = "completed" if task.get("status") == "reviewed" else task.get("status")
                row = {"start": start, "end": end, "kind": status}
                if task.get("background") or ranges.get(key, {}).get("background"):
                    row["background"] = True
                ranges[key] = row
        return sorted(ranges.values(), key=lambda row: row["start"])

    def performance_events(self, now):
        cutoff = now - HISTORY_SECONDS
        events = {}
        rows = self.performance_task_rows(cutoff)
        for task in rows:
            name = task.get("name", "")
            identity = task.get("run_id") or task.get("task_id") or task.get("id")
            status = task.get("status")
            if status == "reviewed":
                status = "completed"
            for kind, stamp in (("started", task.get("started")), (status, task.get("ended"))):
                if (kind in {"started", "completed", "failed", "cancelled"}
                        and isinstance(stamp, (int, float)) and cutoff <= stamp <= now):
                    if kind == "started" and stamp == task.get("ended") and status == "cancelled" and task.get("pid") is None:
                        continue
                    key = (identity, kind, stamp)
                    row = {"at": stamp, "kind": kind, "name": name, "run": identity}
                    if task.get("background") or events.get(key, {}).get("background"):
                        row["background"] = True
                    events[key] = row
        return sorted(events.values(), key=lambda event: event["at"])

    def task_events(self, task_ids, after, wait):
        deadline = time.monotonic() + wait
        with self.event_changed:
            while True:
                feed = self.state.get("task_events", [])
                events = [event for event in feed[self.event_offset(feed, after):]
                          if event["task_id"] in task_ids][:100]
                remaining = deadline - time.monotonic()
                if events or remaining <= 0:
                    return {"events": events, "cursor": events[-1]["event_id"] if events else after}
                self.event_changed.wait(remaining)


    def run_dir(self, task):
        return self.directory / "runs" / task["run_id"]

    def capture_download_resume(self, task):
        marker = self.run_dir(task) / "download-ready"
        if marker.is_file():
            try:
                command = download_resume_command(marker)
                if command:
                    task["handoff_resume_command"] = command
            except (OSError, ValueError) as error:
                task.pop("handoff_resume_command", None)
                task["handoff_resume_error"] = str(error)

    def restore_download_handoff(self, task):
        """Preserve a completed download after losing its parked process."""
        queue = self.state["queue"]
        index = next((i for i, other in enumerate(queue) if other["id"] == task["id"]), None)
        if index is not None:
            queue.pop(index)
        remember_run(task)
        task.pop("phase", None)
        command = task.get("handoff_resume_command")
        task.update(status="saved", ended=time.time(),
                    resume_command=command or task["command"],
                    detail="下载已完成；" + ("控制台重启后从下载后入口排队续跑" if command else "原进程已退出，需显式重启原下载入口；请确认脚本有断点或去重检查"))
        if command:
            self.run_dir(task).mkdir(parents=True, exist_ok=True)
            (self.run_dir(task) / "task-result.json").write_text(json.dumps(task, ensure_ascii=False), encoding="utf-8")
            copy = resume_task(task)
            copy["command"] = command
            change_phase(copy, "queued")
            queue.insert(index if index is not None else 0, copy)
        else:
            task["download_restart_required"] = True
            self.state["history"].insert(0, task)

    @staticmethod
    def experiment_number(title):
        match = re.match(r"^v([0-9]{1,10})([a-z]*)(?=\s|[·：:]|$)", title)
        return f"v{int(match[1]):02d}{match[2]}" if match else None

    def reserve_experiment_number(self, minimum=1, requested_number=None):
        if type(minimum) is not int or not 1 <= minimum <= 10**9:
            raise ValueError("最小编号必须是 1 至 10 亿的整数")
        with self.lock:
            if self.stopping or self.shutdown_pending:
                raise ValueError("服务正在停止")
            reservations = self.state.setdefault("experiment_numbers", {})
            rows = [*self.state["queue"], *self.state["downloads"], *self.state["active"].values(),
                    *self.state["history"], *self.state.get("task_events", [])]
            if requested_number is not None:
                if not isinstance(requested_number, str) or not re.fullmatch(r"v[0-9]{1,10}[a-z]+", requested_number):
                    raise ValueError("显式预留须使用带小写字母后缀的编号，例如 v365a")
                number = self.experiment_number(requested_number)
                if int(re.match(r"v([0-9]+)", number)[1]) < 1:
                    raise ValueError("实验编号须大于零")
                if number in reservations or any(self.experiment_number(task.get("name", "")) == number for task in rows):
                    raise ValueError("该实验编号已存在")
            else:
                names = [*reservations, *(task.get("name", "") for task in rows)]
                used = [int(match[1]) for name in names
                        for match in [re.match(r"^v([0-9]{1,10})(?=\b|[a-zA-Z])", name)] if match]
                number = f"v{max(minimum, max(used, default=0) + 1):02d}"
            reservation = {"number": number, "reservation_token": secrets.token_urlsafe(24)}
            reservations[number] = reservation
            try:
                self.save(state_changed=False)
            except OSError:
                del reservations[number]
                raise
            return dict(reservation)

    def verify_experiment_number(self, number, token):
        if not isinstance(number, str) or not isinstance(token, str):
            raise ValueError("需要实验编号和领号凭证")
        reservation = self.state.get("experiment_numbers", {}).get(number)
        if not reservation or not secrets.compare_digest(reservation["reservation_token"].encode(), token.encode()):
            raise ValueError("实验编号或领号凭证无效")
        return {"number": number, "task_id": reservation.get("task_id")}

    def restore_queue_pause(self):
        if not self.state["paused"]:
            self.state.pop("queue_pause", None)
            return
        saved = self.state.get("queue_pause")
        if saved is None and "queue_pause" not in self.state:
            self.pause_queue("手动暂停")
            return
        try:
            if (not isinstance(saved, dict) or not isinstance(saved.get("id"), str)
                    or type(saved.get("version")) is not int or saved["version"] < 0
                    or not isinstance(saved.get("reason"), str)):
                raise ValueError("暂停记录结构无效")
            saved["condition"] = validate_condition(saved.get("condition"))
        except (ValueError, TypeError) as error:
            self.pause_queue(f"恢复条件无效，已改为手动恢复：{error}")
            print(self.state["queue_pause"]["reason"], file=sys.stderr, flush=True)

    def pause_queue(self, reason, condition=None):
        self.state["paused"] = True
        self.state["queue_pause"] = dict(id=uuid4().hex, version=0, reason=reason,
                                         condition=condition or {"mode": "manual"})
        self.queue_resume_progress = {}
        self.queue_resume_tick = None

    def resume_queue(self):
        self.state["paused"] = False
        self.state.pop("queue_pause", None)
        self.queue_resume_progress = {}
        self.queue_resume_tick = None

    def queue_resume_view(self):
        pause = self.state.get("queue_pause")
        progress = {}
        if (pause and pause["condition"]["mode"] in GPU_MODES and self.samples
                and self.queue_resume_tick is not None and self.queue_resume_tick == self.last_gpu_sample_tick
                and 0 <= time.monotonic() - self.queue_resume_tick <= 2 * SAMPLE_SECONDS):
            condition = pause["condition"]
            sample = self.samples[-1]
            gpu = next((gpu for gpu in sample["gpu"] if gpu["index"] == condition["gpu"]), None)
            readings = read_gpu_sample(condition, gpu)
            if readings is not None:
                progress = dict(last_sample_at=sample["at"], **readings)
                progress.update(satisfied=self.queue_resume_progress.get("satisfied", False),
                                elapsed=self.queue_resume_progress.get("elapsed", 0))
        return dict(paused=self.state["paused"], pause=pause, progress=progress,
                    sample_available="last_sample_at" in progress)

    def automatic_queue_resume(self, pause, wall, snapshot=None):
        if not self.state["paused"] or self.state.get("queue_pause") is not pause:
            return False
        notices = self.state.setdefault("queue_resume_notices", [])
        notices.append({
            "condition": pause["condition"], "at": wall, "snapshot": snapshot,
            "codex_thread_id": pause.get("codex_thread_id"),
        })
        progress, tick = self.queue_resume_progress, self.queue_resume_tick
        self.resume_queue()
        try:
            self.save()
        except OSError as error:
            notices.pop()
            self.state.update(paused=True, queue_pause=pause)
            self.queue_resume_progress, self.queue_resume_tick = progress, tick
            print(f"队列恢复状态保存失败：{error}", file=sys.stderr, flush=True)
            return False
        return True

    def evaluate_queue_resume(self, sample, tick, identity):
        pause = self.state.get("queue_pause")
        if not self.state["paused"] or not pause or (pause["id"], pause["version"]) != identity:
            return
        condition = pause["condition"]
        if condition["mode"] not in GPU_MODES:
            return
        fresh = 0 <= time.monotonic() - tick <= SAMPLE_SECONDS
        gpu = next((gpu for gpu in sample["gpu"] if gpu["index"] == condition["gpu"]), None) if fresh else None
        self.queue_resume_tick = tick if fresh else None
        self.queue_resume_progress, snapshot = evaluate_gpu_condition(
            condition, self.queue_resume_progress, gpu, sample["at"], tick, 2 * SAMPLE_SECONDS)
        if snapshot is not None:
            if time.monotonic() - tick <= SAMPLE_SECONDS:
                self.automatic_queue_resume(pause, sample["at"], snapshot)
            else:
                self.queue_resume_progress = {}
                self.queue_resume_tick = None

    @staticmethod
    def set_pending_hold(task, paused, resume_at):
        if type(paused) is not bool:
            raise ValueError("任务暂停标志须为布尔值")
        if resume_at is not None and (type(resume_at) not in (int, float)
                                     or not 0 < resume_at <= 253402300799
                                     or not paused):
            raise ValueError("计划恢复须为暂停任务指定有效时间")
        if paused:
            task["queue_held"] = True
            if resume_at is not None:
                task["queue_resume_at"] = resume_at
                return
        else:
            task.pop("queue_held", None)
        task.pop("queue_resume_at", None)

    def submit(self, data):
        command = data.get("command", "").strip()
        if not command:
            raise ValueError("请输入实验命令")
        cwd = Path(data.get("cwd") or self.cwd).expanduser().resolve()
        if not cwd.is_dir():
            raise ValueError(f"工作目录不存在：{cwd}")
        task = {
            "id": uuid4().hex, "name": data.get("name", "").strip() or command.splitlines()[0][:120],
            "command": command, "cwd": str(cwd), "stderr": data.get("stderr", "").strip(),
            "save_hint": "",
            "download": "",
            "download_first": any(DOWNLOAD_START.fullmatch(line) for line in command.splitlines()),
            "pause_on_failure": bool(data.get("pause_on_failure")),
        }
        thread_id = data.get("codex_thread_id")
        if thread_id:
            codex_thread_uri(thread_id)
            task["codex_thread_id"] = thread_id
        task["maintenance"] = validate_maintenance(data.get("maintenance", False))
        task["background"] = validate_background(data.get("background", False), task["download_first"])
        self.set_pending_hold(task, data.get("queue_held", False), data.get("queue_resume_at"))
        number = self.experiment_number(task["name"])
        reservation = self.state.get("experiment_numbers", {}).get(number)
        if reservation or "reservation_token" in data:
            proof = self.verify_experiment_number(number, data.get("reservation_token"))
            if proof["task_id"]:
                raise ValueError("该实验编号已用于提交任务")
            reservation["task_id"] = task["id"]
        self.enqueue(task)
        return task["id"]

    def enqueue(self, task):
        key = "downloads" if task["download"] or task.get("download_first") else "queue"
        change_phase(task, "queued")
        self.state[key].append(task)

    def action(self, data):
        with self.lock:
            action = data.get("action")
            task_id = None
            if self.shutdown_pending or self.stopping:
                raise ValueError("服务正在停止")
            if action == "submit":
                task_id = self.submit(data)
            elif action == "delete_history":
                ids = data.get("ids")
                if not isinstance(ids, list) or not ids or not all(isinstance(item, str) for item in ids):
                    raise ValueError("请选择要删除的历史记录")
                selected = set(ids)
                history = self.state["history"]
                if not selected <= {task["id"] for task in history}:
                    raise ValueError("部分任务已不在历史记录中，请刷新后重试")
                self.state["history"] = [task for task in history if task["id"] not in selected]
            elif action == "set_maintenance":
                value = validate_maintenance(data.get("value"))
                tasks = [*self.state["queue"], *self.state["downloads"], *self.state["active"].values()]
                task = next((item for item in tasks if item["id"] == data.get("id")), None)
                if task is None:
                    raise ValueError("只能修改等待或运行中的维护任务标志")
                task["maintenance"] = value
                remember_run(task)
            elif action == "queue_cancel":
                self.cancel_pending(data.get("id"))
            elif action == "set_queue_hold":
                task = next((item for key in ("queue", "downloads") for item in self.state[key]
                             if item["id"] == data.get("id")), None)
                if task is None:
                    download = self.state["active"].get("download")
                    if (download and download["id"] == data.get("id")
                            and download["status"] in {"starting", "running", "paused"}):
                        task = download
                if task is None:
                    raise ValueError("只能修改排队任务或当前下载任务的第二阶段计划")
                self.set_pending_hold(task, data.get("queue_held"), data.get("queue_resume_at"))
            elif action == "queue_move":
                move_pending(self.state, data.get("id"), data.get("direction"))
            elif action in {"queue_pause", "set_queue_resume"}:
                if action == "queue_pause" and type(data.get("value")) is not bool:
                    raise ValueError("队列暂停标志须为布尔值")
                if action == "queue_pause" and not data["value"]:
                    self.resume_queue()
                else:
                    condition = validate_condition(data.get("condition", {"mode": "manual"}),
                                                   now=time.time(), gpus=self.fresh_gpus())
                    thread_id = data.get("codex_thread_id")
                    if thread_id is not None:
                        codex_thread_uri(thread_id)
                    if action == "queue_pause":
                        self.pause_queue("手动暂停", condition)
                        if thread_id:
                            self.state["queue_pause"]["codex_thread_id"] = thread_id
                    else:
                        pause = self.state.get("queue_pause")
                        if (not self.state["paused"] or not pause or pause["id"] != data.get("pause_id")
                                or pause["version"] != data.get("version")):
                            raise ValueError("全局暂停或恢复条件已变化，请重新打开编辑")
                        pause.update(condition=condition, version=pause["version"] + 1,
                                     codex_thread_id=thread_id)
                        self.queue_resume_progress = {}
                        self.queue_resume_tick = None
            elif action == "auto_shutdown":
                self.apply_settings({"auto_shutdown": data["value"]}, persist=True)
            elif action == "save_settings":
                self.apply_settings(data["settings"], persist=True)
                self.state_revision += 1
                return None
            elif action == "set_background":
                tasks = [*self.state["queue"], *self.state["active"].values(), *self.state["history"]]
                task = next((item for item in tasks if item["id"] == data.get("id")), None)
                if task is None:
                    raise ValueError("任务记录不存在")
                task["background"] = validate_background(data.get("value"), bool(task.get("download_first") or task.get("download")))
            elif action == "stop_background":
                task = next((item for item in self.state["queue"]
                             if item["id"] == data.get("id") and item.get("background")), None)
                if task is None or task.get("status") == "waiting":
                    raise ValueError("此空闲任务当前不在等待队列")
                self.state["queue"].remove(task)
                change_phase(task, None)
                task.update(status="saved", resume_command=task["command"], ended=time.time(),
                            detail="用户停止等待中的空闲任务；不会自动恢复")
                task.setdefault("started", task["ended"])
                task.setdefault("run_id", task.get("last_yield_run_id") or uuid4().hex)
                self.run_dir(task).mkdir(parents=True, exist_ok=True)
                self.state["history"].insert(0, task)
            elif action in {"retry", "review"}:
                task = next((item for item in self.state["history"] if item["id"] == data.get("id")), None)
                if task is None:
                    raise ValueError("任务记录不存在")
                if action == "review":
                    note = data.get("note", "").strip()
                    if task["status"] not in {"completed", "reviewed"} or not note:
                        raise ValueError("仅可为已完成任务填写审阅意见")
                    task.update(status="reviewed", note=note)
                else:
                    if task["status"] not in {"saved", "cancelled", "failed"}:
                        raise ValueError("此任务不可重新入队")
                    copy = {key: task[key] for key in (
                        "id", "name", "command", "cwd", "stderr", "save_hint", "download", "pause_on_failure"
                    )}
                    copy.update(save_hint="", maintenance=task.get("maintenance", False), download_first=task.get("download_first", False),
                                background=validate_background(data.get("background", task.get("background", False)), task.get("download_first", False)))
                    for field in ("yield_count", "last_yield_run_id", "codex_thread_id"):
                        if field in task:
                            copy[field] = task[field]
                    if task["status"] == "saved":
                        for field in ("queue_held", "queue_resume_at"):
                            if field in task:
                                copy[field] = task[field]
                        if task.get("maintenance_run_ids"):
                            copy["maintenance_run_ids"] = list(task["maintenance_run_ids"])
                        copy.update(command=task["resume_command"], download="", download_first=bool(task.get("download_restart_required") and task.get("download_first")))
                        self.state["history"].remove(task)
                    else:
                        copy["id"] = uuid4().hex
                    self.enqueue(copy)
            else:
                self.control(data)
            self.save()
            return task_id

    def cancel_pending(self, task_id):
        """Remove waiting work under the scheduler lock."""
        for key in ("queue", "downloads"):
            queue = self.state[key]
            task = next((item for item in queue if item["id"] == task_id), None)
            if task is None:
                continue
            process = self.parked.get(task.get("run_id"))
            if task.get("status") == "waiting" and process is None:
                raise ValueError("等待进程已切换，请刷新队列")
            queue.remove(task)
            if process is not None:
                change_phase(task, "cancelling")
                task["status"] = "cancelling"
                self.stop_group(process)
            else:
                ended = time.time()
                change_phase(task, None, ended)
                task.setdefault("started", ended)
                task.setdefault("run_id", task.get("last_yield_run_id") or uuid4().hex)
                task.update(status="cancelled", ended=ended, exit_code=None,
                            detail="用户取消等待中的任务")
                self.state["history"].insert(0, task)
            return
        raise ValueError("只允许取消队列中的等待任务，请刷新队列")

    def control(self, data):
        action = data["action"]
        slot = data.get("slot", "main")
        task = self.state["active"].get(slot)
        process = self.processes.get(slot)
        if task is None or process is None or task["id"] != data.get("id") or process.poll() is not None:
            raise ValueError("任务已切换或退出")
        if action == "pause_on_failure":
            task["pause_on_failure"] = bool(data["value"])
            return
        if action == "terminate":
            change_phase(task, "cancelling")
            task["status"] = "cancelling"
            self.stop_group(process)
        elif action == "pause" and task["status"] == "running":
            os.killpg(process.pid, signal.SIGSTOP)
            change_phase(task, "paused")
            task["status"] = "paused"
        elif action == "resume" and task["status"] == "paused":
            os.killpg(process.pid, signal.SIGCONT)
            change_phase(task, "download" if slot == "download" else "experiment")
            task["status"] = "running"
        elif action == "save" and slot == "main" and task["save_hint"] and task["status"] in {"running", "saving"}:
            self.request_save(task, "manual")
        else:
            raise ValueError("此操作当前不可用")

    def request_save(self, task, reason):
        """Caller holds self.lock. Never send repeated checkpoint requests."""
        if task["status"] == "saving":
            if reason == "manual":
                task["save_reason"] = "manual"
            return
        (self.run_dir(task) / "save.request").touch()
        change_phase(task, "saving")
        task.update(status="saving", save_requested=time.time(), save_reason=reason)

    @staticmethod
    def stop_group(process):
        try:
            os.killpg(process.pid, signal.SIGTERM)
            os.killpg(process.pid, signal.SIGCONT)
        except ProcessLookupError:
            return

        def escalate():
            time.sleep(5)
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        threading.Thread(target=escalate, daemon=True).start()

    def discover_script_state(self):
        for task in self.state["active"].values():
            capability = self.run_dir(task) / "save-capability"
            try:
                with capability.open("rb") as stream:
                    task["save_hint"] = stream.read(1024).decode("utf-8", errors="replace").strip()
            except OSError:
                task["save_hint"] = ""

        task = self.state["active"].get("download")
        process = self.processes.get("download")
        if not task or not process or not task.get("download_first") or task["status"] != "running":
            return
        if not (self.run_dir(task) / "download-ready").is_file():
            return
        try:
            stat = Path(f"/proc/{process.pid}/stat").read_text()
        except FileNotFoundError:
            return
        if stat.rsplit(")", 1)[1].split()[0] != "T":
            return
        self.capture_download_resume(task)
        self.state["active"].pop("download")
        self.processes.pop("download")
        self.parked[task["run_id"]] = process
        change_phase(task, "handoff")
        task["status"] = "waiting"
        self.state["queue"].insert(0, task)
        self.save()
        self.terminal("download", task, "下载结束，等待主队列调度")

    def schedule(self):
        while not self.stopping:
            self.schedule_once()
            time.sleep(0.2)

    def task_status(self, task_id):
        keys = ("name", "status", "phase", "run_id", "exit_code", "queue_held", "queue_resume_at")

        def result(task, location, slot=None):
            return dict(task_id=task_id, location=location, slot=slot,
                        **{key: task[key] for key in keys if key in task})

        with self.lock:
            for slot, task in self.state["active"].items():
                if task["id"] == task_id:
                    return result(task, "active", slot)
            for slot, location in (("main", "queue"), ("download", "downloads")):
                queue = self.state[location]
                for index, task in enumerate(queue):
                    if task["id"] == task_id:
                        status = result(task, location, slot)
                        status["scheduling"] = self.pending_context(queue, index, slot)
                        return status
            for task in self.state["history"]:
                if task["id"] == task_id:
                    return result(task, "history")
        return dict(task_id=task_id, location="not_found")

    def pending_context(self, queue, index, slot):
        """Describe a pending task while the owning console lock is held."""
        task = queue[index]
        main = slot == "main"
        background = bool(task.get("background"))
        position = (1 + sum(bool(other.get("background")) == background for other in queue[:index])
                    if main else index + 1)
        ahead = main_tasks_ahead(queue, index) if main else index
        held = bool(task.get("queue_held"))
        occupied = slot in self.state["active"]
        paused = self.state["paused"]
        condition = (self.state.get("queue_pause") or {}).get("condition") if paused else None
        blockers = []
        for blocked, reason in (
            (self.shutdown_pending, "shutdown_pending"),
            (main and held, "task_held"),
            (main and paused, "main_paused"),
            (main and self.notifying, "notification_in_progress"),
            (occupied, "slot_occupied"),
            (ahead > 0, "tasks_ahead"),
        ):
            if blocked:
                blockers.append(reason)
        return dict(queue="download" if not main else ("background" if background else "ordinary"),
                    position=position, tasks_ahead=ahead, slot_occupied=occupied,
                    queue_held=held, queue_resume_at=task.get("queue_resume_at"),
                    hold_applies_to="current_stage" if main else "after_handoff",
                    main_paused=paused, main_resume_condition=dict(condition) if condition else None,
                    blockers=blockers)

    def schedule_once(self):
        with self.lock:
            if not self.shutdown_pending:
                now = time.time()
                pause = self.state.get("queue_pause")
                if pause and pause["condition"]["mode"] == "time" and pause["condition"]["at"] <= now:
                    self.automatic_queue_resume(pause, now)
                released = False
                for task in self.state["queue"]:
                    deadline = task.get("queue_resume_at")
                    if task.get("queue_held") and deadline is not None and deadline <= now:
                        self.set_pending_hold(task, False, None)
                        released = True
                if released:
                    self.save()
                self.discover_script_state()
                current = self.state["active"].get("main")
                if should_yield(current, self.state["queue"], self.state["paused"]):
                    self.request_save(current, "preempt")
                    self.save()
            for slot, key in (("download", "downloads"), ("main", "queue")):
                if self.shutdown_pending or slot in self.state["active"] or not self.state[key]:
                    continue
                if slot == "main" and (self.state["paused"] or self.notifying):
                    continue
                queue = self.state[key]
                if slot == "main":
                    index = next_main_index(queue)
                else:
                    index = 0  # A download task hold applies after handoff to the main queue.
                if index is None:
                    continue
                task = self.state[key].pop(index)
                if task.get("status") == "waiting":
                    process = self.parked.pop(task["run_id"])
                    self.processes[slot] = process
                    self.state["active"][slot] = task
                    change_phase(task, "experiment")
                    task["status"] = "running"
                    self.save()
                    try:
                        os.killpg(process.pid, signal.SIGCONT)
                    except ProcessLookupError:
                        pass
                    self.terminal(slot, task, "开始实验阶段，恢复原进程")
                    continue
                change_phase(task, "starting")
                task.setdefault("started", time.time())
                task.update(run_id=uuid4().hex, status="starting")
                remember_run(task)
                self.state["active"][slot] = task
                self.save()
                threading.Thread(target=self.execute, args=(slot, task), daemon=True).start()

    @staticmethod
    def terminal(slot, task, message):
        print(f"\n{'=' * 64}\n[{slot}] {task['name']} · {message}\n{'=' * 64}", flush=True)

    @staticmethod
    def pump(source, log, destination):
        with source, log.open("ab", buffering=0) as output:
            web_output = None
            if log.name == "stderr":
                web_output = log.with_name("stderr.web").open("ab", buffering=0)
            try:
                Console.copy_output(source, output, destination, web_output)
            finally:
                if web_output is not None:
                    web_output.close()

    @staticmethod
    def copy_output(source, output, destination, web_output):
        pending = b""
        while chunk := source.read1(16384):
            output.write(chunk)
            if web_output is not None:
                lines = re.split(rb"[\r\n]", pending + chunk)
                pending = lines.pop()
                for line in lines:
                    clean = clean_stderr_line(line)
                    if clean.strip():
                        web_output.write(clean + b"\n")
                if len(pending) > 65536:
                    web_output.write(pending)
                    pending = b""
            try:
                destination.write(chunk)
                destination.flush()
            except OSError:
                pass
        if web_output is not None:
            clean = clean_stderr_line(pending)
            if clean.strip():
                web_output.write(clean)

    def execute(self, slot, task):
        code = None
        detail = ""
        resume = None
        run = self.run_dir(task)
        self.terminal(slot, task, "开始")
        try:
            run.mkdir(parents=True)
            env = os.environ.copy()
            env.update(
                TASK_CONSOLE_TASK_ID=task["id"],
                TASK_CONSOLE_SAVE_CAPABILITY=str(run / "save-capability"),
                TASK_CONSOLE_DOWNLOAD_READY=str(run / "download-ready"),
                TASK_CONSOLE_PHASE=slot,
                TASK_CONSOLE_SAVE_REQUEST=str(run / "save.request"),
                TASK_CONSOLE_SAVE_RESULT=str(run / "save-result.json"),
                PYTHONUNBUFFERED="1",
            )
            with self.lock:
                if self.stopping:
                    raise RuntimeError("服务正在停止")
                process = subprocess.Popen(
                    ["bash", "-c", (task["download"] or task["command"]) if slot == "download" else task["command"]],
                    cwd=task["cwd"], env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
                )
                self.processes[slot] = process
                change_phase(task, "download" if slot == "download" else "experiment")
                task.update(pid=process.pid, status="running")
                self.save()
            readers = []
            for stream, name, terminal in (
                (process.stdout, "stdout", sys.stdout.buffer),
                (process.stderr, "stderr", sys.stderr.buffer),
            ):
                reader = threading.Thread(target=self.pump, args=(stream, run / name, terminal), daemon=True)
                reader.start()
                readers.append(reader)
            code = process.wait()
            exited_at = time.time()
            if task["status"] == "cancelling" or self.stopping:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            for reader in readers:
                reader.join(timeout=1)
            if task.get("maintenance") and any(reader.is_alive() for reader in readers):
                detail = "维护任务输出管道仍未关闭，保留运行记录以便排查"
            if task["status"] == "saving":
                try:
                    result = json.loads((run / "save-result.json").read_text())
                    if code == 0 and result.get("ok") is True:
                        resume = result["resume_command"].strip()
                    if not resume:
                        detail = str(result.get("error") or "保存未成功或续跑命令为空")
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    detail = "保存结果缺失或格式错误"
        except (OSError, RuntimeError) as error:
            detail = str(error)
        self.finish(slot, task, code, detail, resume, exited_at if code is not None else time.time())

    def finish(self, slot, task, code, detail, resume, ended):
        with self.lock:
            if self.state["active"].get("main") is task:
                slot = "main"
            parked = self.parked.pop(task["run_id"], None)
            if self.stopping and task["status"] != "cancelling" and (parked is not None or (slot == "download" and (self.run_dir(task) / "download-ready").is_file())):
                self.capture_download_resume(task)
                # A parked handoff no longer owns the download slot; a newer
                # download may already be running there during shutdown.
                if self.state["active"].get(slot) is task:
                    self.processes.pop(slot, None)
                    self.state["active"].pop(slot, None)
                self.restore_download_handoff(task)
                self.save()
                self.terminal(slot, task, "下载成果已保留；重启后恢复调度")
                return
            if parked is not None and task in self.state["queue"]:
                self.state["queue"].remove(task)
            status = "failed"
            if parked is not None and task["status"] == "cancelling":
                detail = "用户取消下载完成后等待调度的任务"
            if slot == "download" and task.get("download_first") and code == 0 and not detail:
                detail = "进程在交接到实验阶段前退出"
            if task["status"] == "cancelling" or self.stopping:
                status = "cancelled"
            elif resume:
                status = "saved"
                task["resume_command"] = resume
            elif code == 0 and not detail:
                status = "completed"
            purged = False
            if status == "completed" and slot == "main" and task.get("maintenance"):
                try:
                    remember_run(task)
                    purge_runs(self.directory, task)
                    purged = True
                except (OSError, ValueError, TypeError) as error:
                    status = "failed"
                    detail = "维护任务清理失败，保留错误记录：" + str(error)
            change_phase(task, None, ended)
            task.update(status=status, exit_code=code, ended=ended, detail=detail)
            if purged:
                fields = ("id", "run_id", "name", "started", "ended", "status", "background")
                self.maintenance_transitions.append({key: task.get(key) for key in fields})
            if parked is None:
                self.processes.pop(slot, None)
                self.state["active"].pop(slot)
            if slot == "download" and status == "completed":
                remember_run(task)
                retention = {"maintenance": task.get("maintenance", False),
                             "maintenance_run_ids": list(task.get("maintenance_run_ids", []))}
                for field in ("codex_thread_id", "queue_held", "queue_resume_at"):
                    if field in task:
                        retention[field] = task[field]
                task = {**{key: task[key] for key in (
                    "id", "name", "command", "cwd", "stderr", "save_hint", "pause_on_failure",
                    "started", "phase_seconds"
                )}, "performance": task.get("performance", {}), **retention}
                change_phase(task, "handoff", ended)
                task["download"] = ""
                self.state["queue"].insert(0, task)
            elif (status == "saved" and task.get("background")
                  and task.get("save_reason") == "preempt" and not self.stopping):
                # Keep one logical task, but retain each checkpoint cycle on disk.
                (self.run_dir(task) / "task-result.json").write_text(
                    json.dumps(task, ensure_ascii=False), encoding="utf-8")
                copy = resume_task(task)
                copy.update(yield_count=task.get("yield_count", 0) + 1,
                            last_yield_run_id=task["run_id"])
                self.enqueue(copy)
            elif not purged:
                self.state["history"].insert(0, task)
            if slot == "main" and status == "failed" and task["pause_on_failure"]:
                self.pause_queue(f"任务失败：{task['name']}")
            notify = not purged and status != "saved" and (slot == "main" or status != "completed")
            if notify:
                self.notifying += 1
            self.save()
        self.terminal(slot, task, f"{LABELS[status]} · exit {code} {detail}".strip())
        if notify:
            try:
                self.notify(task)
            finally:
                with self.lock:
                    self.notifying -= 1

    @staticmethod
    def call_tool(arguments, timeout):
        try:
            return subprocess.run(arguments, timeout=timeout, check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"工具调用失败：{error}", file=sys.stderr, flush=True)
            return False

    def can_shutdown(self, task):
        return (
            not self.stopping and not self.shutdown_pending and bool(self.shutdown_command) and self.state["auto_shutdown"]
            and not self.state["downloads"] and not self.state["active"]
            and (not self.state["queue"] or (
                self.state["paused"] and task["status"] == "failed" and task["pause_on_failure"]
            ))
        )

    def acknowledge_task_event(self, task_id, cursor):
        if not isinstance(task_id, str) or type(cursor) is not int or cursor < 0:
            raise ValueError("无效任务事件确认")
        with self.lock:
            events = self.state.get("task_events", [])
            offset = self.event_offset(events, cursor)
            if cursor and (not offset or events[offset - 1]["event_id"] != cursor
                           or events[offset - 1]["task_id"] != task_id):
                raise ValueError("事件游标不属于此任务")
            changed = False
            for event in events[:offset]:
                if event["task_id"] == task_id and not event.get("acknowledged"):
                    event["acknowledged"] = True
                    changed = True
            if changed:
                self.save()

    def clear_acknowledged_notifications(self):
        while not self.stopping:
            with self.lock:
                pending = [
                    (event, event["notification_id"])
                    for event in self.state.get("task_events", [])
                    if self.clear_on_ack and event.get("acknowledged") and event.get("notification_id")
                    and not event.get("notification_cleared")
                    and event.get("notification_clear_attempts", 0) < 6
                    and event.get("notification_retry_at", 0) <= time.time()
                ]
            for event, notification_id in pending:
                with self.lock:
                    if self.stopping or not self.clear_on_ack:
                        break
                try:
                    notification_request(dict(action="clear", notification_id=notification_id))
                    accepted = True
                except (OSError, ValueError):
                    accepted = False
                with self.lock:
                    event["notification_cleared"] = accepted
                    attempts = event.get("notification_clear_attempts", 0) + 1
                    event["notification_clear_attempts"] = attempts
                    event["notification_retry_at"] = time.time() + min(300, 5 * 2 ** attempts)
                    self.save()
            time.sleep(2)

    def push_notification(self, title, message, status, source, event):
        body = dict(title=title, message=message, status=status)
        if self.notify_source:
            body["source"] = self.notify_source
        workspace = os.environ.get("EXPERIMENT_NOTIFY_WORKSPACE")
        if workspace:
            body["workspace"] = workspace
        if source.get("codex_thread_id"):
            body["codex_thread_id"] = source["codex_thread_id"]
        if event is not None:
            body["notification_id"] = uuid4().hex[:16]
        try:
            receipt = notification_request(body)
            accepted = True
        except (OSError, ValueError) as error:
            print(f"Windows 通知投递失败：{error}", file=sys.stderr, flush=True)
            accepted = False
        else:
            notification_id = receipt.get("notification_id")
            if event is not None and notification_id == body["notification_id"]:
                with self.lock:
                    event["notification_id"] = notification_id
                    self.save(state_changed=False)
        return accepted

    def fallback_email(self, title, message):
        if self.recipient:
            return self.call_tool([sys.executable, str(TOOLS / "send_email.py"), "--",
                                   self.recipient, title, message], 45)
        print("未配置兜底邮件收件人", file=sys.stderr, flush=True)
        return False

    def notify(self, task):
        status = task["status"]
        title = f"{LABELS[status]} · {task['name']}"[:200]
        elapsed = int(task["ended"] - task["started"])
        message = f"退出码：{task['exit_code']}\n耗时：{elapsed} 秒\n{task['detail']}"
        with self.lock:
            event = next((entry for entry in reversed(self.state.get("task_events", []))
                          if entry["task_id"] == task["id"] and entry["ended"] == task["ended"]), None)
        accepted = self.push_notification(title, message, "interrupted" if status == "cancelled" else status,
                                          task, event)
        ended_at = datetime.fromtimestamp(task["ended"]).time()
        if accepted or daytime(9, 20) <= ended_at <= daytime(18, 30):
            return
        with self.lock:
            shutdown = self.can_shutdown(task)
            if shutdown:
                self.shutdown_pending = True
            shutdown_command = list(self.shutdown_command)
            count = len(self.state["queue"])
        try:
            message += f"\n后续待执行任务：{count} 项"
            if shutdown:
                message += "\n兜底邮件投递尝试结束后将尝试自动关机。"
            self.fallback_email(title, message)
            if shutdown:
                self.call_tool(shutdown_command, 120)
        finally:
            if shutdown:
                with self.lock:
                    self.shutdown_pending = False

    def fresh_gpus(self):
        if self.last_gpu_sample_tick is None or time.monotonic() - self.last_gpu_sample_tick > 2 * SAMPLE_SECONDS:
            return []
        return self.samples[-1]["gpu"]

    def deliver_queue_resume_notices(self):
        while True:
            with self.event_changed:
                if self.stopping:
                    return
                notices = self.state.get("queue_resume_notices", [])
                if not notices:
                    self.event_changed.wait(1)
                    continue
                notice = notices.pop(0)
                try:
                    self.save(state_changed=False)
                except OSError as error:
                    notices.insert(0, notice)
                    print(f"队列恢复通知状态保存失败：{error}", file=sys.stderr, flush=True)
                    self.event_changed.wait(5)
                    continue
            self.notify_queue_resume(notice)

    def notify_queue_resume(self, notice):
        condition = notice["condition"]
        gpu = notice["snapshot"]
        if condition["mode"] == "time":
            reason = "已到达指定时间"
        elif condition["mode"] == "gpu_idle":
            reason = f"GPU {condition['gpu']} 持续空闲 {condition['duration']:g} 秒，检测到 {gpu['compute_processes']} 个计算进程"
        else:
            reason = (f"GPU {condition['gpu']} 可用显存 {gpu['free']/1024:.2f} / {gpu['total']/1024:.2f} GiB，"
                      f"达到 {condition['minimum_mib']/1024:.2f} GiB 并持续 {condition['duration']:g} 秒")
        at = datetime.fromtimestamp(notice["at"])
        message = f"{reason}\n触发时间：{at:%Y-%m-%d %H:%M:%S}"
        try:
            if not self.push_notification("队列已自动恢复", message, "completed", notice, None):
                if not daytime(9, 20) <= at.time() <= daytime(18, 30):
                    self.fallback_email("队列已自动恢复", message)
        except (OSError, ValueError) as error:
            print(f"队列恢复通知失败：{error}", file=sys.stderr, flush=True)

    def sample(self):
        previous = cpu_ticks()
        previous_pressure = pressure_totals()
        previous_tick = time.monotonic()
        deadline = previous_tick + SAMPLE_SECONDS
        while not self.stopping:
            time.sleep(max(0, deadline - time.monotonic()))
            deadline += SAMPLE_SECONDS
            if self.stopping:
                return
            current = cpu_ticks()
            current_pressure = pressure_totals()
            tick = time.monotonic()
            delta = [new - old for new, old in zip(current, previous)]
            previous = current
            total, idle, wait = delta
            sample = {
                "at": time.time(), "cpu": round(100 * (total - idle - wait) / max(total, 1), 1),
                "psi": pressure_percent(previous_pressure, current_pressure, tick - previous_tick),
                "gpu": [],
            }
            previous_pressure, previous_tick = current_pressure, tick
            with self.lock:
                pause = self.state.get("queue_pause")
                condition = pause["condition"] if pause else {}
                identity = (pause["id"], pause["version"]) if pause else None
            try:
                output = subprocess.check_output(
                    ["nvidia-smi", "--query-gpu=index,utilization.gpu,memory.used,memory.total,memory.free,uuid",
                     "--format=csv,noheader,nounits"], timeout=2, stderr=subprocess.DEVNULL, text=True,
                )
                gpus = []
                for line in output.splitlines():
                    fields = [field.strip() for field in line.split(",")]
                    if len(fields) != 6:
                        continue
                    index, usage, used, capacity, free, gpu_uuid = fields
                    if not (index.isdigit() and used.isdigit() and capacity.isdigit() and 0 <= int(used) <= int(capacity) and int(capacity) > 0):
                        continue
                    gpu = dict(index=int(index), usage=int(usage) if usage.isdigit() else 0,
                               used=int(used), total=int(capacity), uuid=gpu_uuid)
                    if free.isdigit():
                        gpu["free"] = int(free)
                    gpus.append(gpu)
                sample["gpu"] = gpus
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
            if condition.get("mode") == "gpu_idle" and sample["gpu"]:
                try:
                    processes = subprocess.run(
                        ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid", "--format=csv,noheader,nounits"],
                        timeout=2, check=True, capture_output=True, text=True)
                    if processes.stderr.strip():
                        raise ValueError("GPU 计算进程查询返回诊断信息")
                    ids = {gpu["uuid"] for gpu in sample["gpu"] if gpu["uuid"].startswith("GPU-")}
                    counts = compute_counts(processes.stdout, ids)
                    for gpu in sample["gpu"]:
                        if gpu["uuid"] in counts:
                            gpu["compute_processes"] = counts[gpu["uuid"]]
                except (OSError, subprocess.SubprocessError, ValueError):
                    pass
            tick = time.monotonic()
            sample["at"] = time.time()
            deadline = max(deadline, tick + 0.5 * SAMPLE_SECONDS)
            with self.lock:
                self.samples.append(sample)
                self.last_gpu_sample_tick = tick
                recorded = False
                for slot, task in self.state["active"].items():
                    process = self.processes.get(slot)
                    if process is not None and process.poll() is None:
                        try:
                            if record_performance(task, sample, self.run_dir(task)):
                                recorded = True
                        except OSError as error:
                            print(f"任务性能采样写入失败：{error}", file=sys.stderr, flush=True)
                try:
                    current_sample = sample if time.monotonic() - tick <= SAMPLE_SECONDS else {**sample, "gpu": []}
                    if not self.shutdown_pending and not self.stopping:
                        self.evaluate_queue_resume(current_sample, tick, identity)
                    if recorded:
                        self.save(state_changed=False)
                except (OSError, ValueError, TypeError, KeyError) as error:
                    print(f"GPU 恢复采样处理失败：{error}", file=sys.stderr, flush=True)

    def logs(self, run_id):
        if not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise ValueError("无效日志 ID")
        with self.lock:
            entries = [*self.state["history"], *self.state["active"].values(), *self.state["queue"]]
            task = next((item for item in entries if item.get("run_id") == run_id), None)
        if not task:
            raise ValueError("日志不存在")
        run = self.run_dir(task)
        stderr = run / "stderr"
        configured = task["stderr"]
        if configured:
            external = Path(task["cwd"]) / configured
            if external.is_file():
                stderr = external
        else:
            redirect = re.search(r"""(?:^|\s)2>>?\s*(?:"([^"]+)"|'([^']+)'|([^\s;&|]+))""", task["command"])
            if redirect:
                external = Path(task["cwd"]) / next(value for value in redirect.groups() if value is not None)
                if external.is_file():
                    stderr = external
        filtered = run / "stderr.web"
        if stderr == run / "stderr" and filtered.is_file():
            stderr_text = read_tail(filtered)
        else:
            stderr_text = web_stderr(read_tail(stderr))
        return {"stdout": read_tail(run / "stdout"), "stderr": stderr_text}

    def close(self):
        with self.lock:
            self.stopping = True
            if (self.state["active"] or self.parked) and not self.state["paused"]:
                self.pause_queue("控制台停止时仍有任务")
            for process in [*self.processes.values(), *self.parked.values()]:
                self.stop_group(process)
            self.save()
        deadline = time.monotonic() + 60
        while (self.state["active"] or self.parked or self.notifying) and time.monotonic() < deadline:
            time.sleep(0.1)


def valid_local_host(host):
    """Allow loopback SSH forwards whose local port differs from our port."""
    if not isinstance(host, str):
        return False
    match = re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::([0-9]{1,5}))?", host, re.I)
    return bool(match and (match[1] is None or 1 <= int(match[1]) <= 65535))


def handler_for(console, port, title="任务控制台", performance_title=None):
    escaped_performance_title = escape(performance_title or f"性能监控 · {title}", quote=True)
    token = secrets.token_urlsafe(32)
    state_epoch = uuid4().hex
    session_names = CodexSessionNames()

    def session_snapshot():
        state = console.state
        return session_names.lookup([*state["queue"], *state["downloads"], *state["history"],
                                     *state["active"].values()])

    def history_version(names):
        ids = {row[SESSION_ID_INDEX].lower() for row in console.history_search_rows}
        relevant = sorted((key, names[key]) for key in ids if key in names)
        digest = hashlib.sha256(json.dumps(relevant, ensure_ascii=False).encode()).hexdigest()
        return f"{state_epoch}-{console.history_revision}-{digest}"

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, data, content_type="application/json; charset=utf-8", etag=None):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if etag:
                self.send_header("ETag", etag)
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not valid_local_host(self.headers.get("Host")):
                self.reply(403, {"error": "无效访问地址"})
                return
            target = urlsplit(self.path)
            escaped_title = escape(console.title or title, quote=True)
            try:
                if target.path == "/":
                    self.reply(200, (TOOLS / "task_console.html").read_text(encoding="utf-8").replace("{{CONSOLE_TITLE}}", escaped_title).encode("utf-8"), "text/html; charset=utf-8")
                elif target.path == "/performance":
                    self.reply(200, (TOOLS / "task_console_performance.html").read_text(encoding="utf-8").replace("{{CONSOLE_TITLE}}", escaped_title).replace("{{PERFORMANCE_TITLE}}", escaped_performance_title).encode("utf-8"), "text/html; charset=utf-8")
                elif target.path == "/api/performance":
                    with console.lock:
                        samples = list(console.samples)
                        if parse_qs(target.query).get("view") == ["latest"]:
                            samples = samples[-1:]
                        payload = {"samples": samples, "interval": SAMPLE_SECONDS,
                                   "retention": HISTORY_SECONDS}
                        if parse_qs(target.query).get("view") == ["latest"]:
                            payload["queue_resume"] = console.queue_resume_view()
                        if parse_qs(target.query).get("events") == ["1"]:
                            now = time.time()
                            payload["events"] = console.performance_events(now)
                            payload["ranges"] = console.performance_ranges(now)
                    self.reply(200, payload)
                elif target.path == "/api/history/search":
                    params = parse_qs(target.query, keep_blank_values=True)
                    if any(len(values) != 1 for values in params.values()):
                        raise ValueError("每个历史搜索参数只能指定一次")
                    query = params.get("q", [""])[0]
                    scope = params.get("scope", ["all"])[0]
                    status = params.get("status", [""])[0]
                    if len(query) > 512 or scope not in {"all", "name", "note"} or status not in ("", *HISTORY_STATUSES):
                        raise ValueError("历史搜索参数无效")
                    with console.lock:
                        names = session_snapshot()
                        rows = console.history_search_rows
                        version = history_version(names)
                    self.reply(200, dict(search_history(rows, names, query, scope, status), revision=version))
                elif target.path in {"/api/state", "/api/client"}:
                    capabilities = {
                        "token": token, "cwd": console.cwd,
                        "background_supported": True, "queue_reorder_supported": True, "queue_hold_supported": True,
                        "queue_cancel_supported": True, "maintenance_supported": True,
                        "history_search_supported": True,
                        "download_resume_supported": True, "history_delete_supported": True, "settings_supported": True, "queue_resume_supported": True, "experiment_numbers_supported": True, "title": console.title or title,
                    }
                    if target.path == "/api/client" or parse_qs(target.query).get("view") == ["client"]:
                        self.reply(200, capabilities)
                    else:
                        metadata_only = parse_qs(target.query).get("view") == ["metadata"]
                        with console.lock:
                            if metadata_only:
                                names = session_snapshot()
                            etag = (f'"{state_epoch}-{console.state_revision}-{int(console.shutdown_pending)}-{session_names.revision}"'
                                    if metadata_only else None)
                            if etag and self.headers.get("If-None-Match") == etag:
                                self.reply(304, b"", etag=etag)
                                return
                            payload = {key: value for key, value in console.state.items()
                                       if key not in {"task_events", "last_event_id", "experiment_numbers", "gpu_watches", "queue_resume_notices"}}
                            payload.update(capabilities, shutdown_pending=console.shutdown_pending)
                            if metadata_only:
                                payload["codex_session_names"] = names
                                payload["history_revision"] = history_version(names)
                            else:
                                payload["samples"] = [console.samples[-1]] if console.samples else []
                            self.reply(200, payload, etag=etag)
                elif target.path == "/api/settings":
                    if self.headers.get("X-Console-Token") != token:
                        self.reply(403, {"error": "无效请求令牌"})
                        return
                    with console.lock:
                        settings = console.web_settings()
                    self.reply(200, settings)
                elif target.path == "/api/queue-resume":
                    if self.headers.get("X-Console-Token") != token:
                        self.reply(403, {"error": "无效请求令牌"})
                        return
                    with console.lock:
                        self.reply(200, console.queue_resume_view())
                elif target.path == "/api/task-status":
                    ids = parse_qs(target.query, keep_blank_values=True).get("task_id", [])
                    if len(ids) != 1 or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", ids[0]):
                        raise ValueError("需要一个有效的任务 ID")
                    self.reply(200, console.task_status(ids[0]))
                elif target.path == "/api/task-events":
                    if self.headers.get("X-Console-Token") != token:
                        self.reply(403, {"error": "无效请求令牌"})
                        return
                    query = parse_qs(target.query)
                    ids = set(query.get("task_id", []))
                    if not 0 < len(ids) <= 100 or any(len(item) > 64 for item in ids):
                        raise ValueError("需要 1 至 100 个任务 ID")
                    after = int(query.get("after", ["0"])[0])
                    wait = int(query.get("wait", ["0"])[0])
                    if after < 0 or not 0 <= wait <= 30:
                        raise ValueError("无效事件游标或等待时间")
                    self.reply(200, console.task_events(ids, after, wait))
                elif target.path == "/api/logs":
                    self.reply(200, console.logs(parse_qs(target.query).get("run", [""])[0]))
                else:
                    self.reply(404, {"error": "页面不存在"})
            except (OSError, ValueError) as error:
                self.reply(400, {"error": str(error)})

        def do_POST(self):
            if (not valid_local_host(self.headers.get("Host")) or
                    self.headers.get("X-Console-Token") != token):
                self.reply(403, {"error": "无效请求令牌"})
                return
            if self.path not in {"/api/action", "/api/task-events/ack",
                                 "/api/experiment-numbers/reserve", "/api/experiment-numbers/verify"}:
                self.reply(404, {"error": "接口不存在"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 256 * 1024:
                    raise ValueError("请求长度无效")
                data = json.loads(self.rfile.read(length))
                if self.path == "/api/experiment-numbers/reserve":
                    self.reply(200, {"ok": True, **console.reserve_experiment_number(data.get("minimum", 1), data.get("number"))})
                    return
                if self.path == "/api/experiment-numbers/verify":
                    with console.lock:
                        result = console.verify_experiment_number(data.get("number"), data.get("reservation_token"))
                    self.reply(200, {"ok": True, **result})
                    return
                if self.path == "/api/task-events/ack":
                    console.acknowledge_task_event(data.get("task_id"), data.get("cursor"))
                    self.reply(200, {"ok": True})
                    return
                task_id = console.action(data)
                response = {"ok": True}
                if task_id is not None:
                    response["task_id"] = task_id
                self.reply(200, response)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
                self.reply(400, {"error": str(error)})

        def log_message(self, *_args):
            pass

    return Handler


def main():
    config_parser = argparse.ArgumentParser(add_help=False)
    config_parser.add_argument("--config", type=Path,
                               default=os.environ.get("EXPERIMENT_CONSOLE_CONFIG"))
    initial, _ = config_parser.parse_known_args()
    parser = argparse.ArgumentParser(description=__doc__, parents=[config_parser])
    config = {}
    if initial.config:
        try:
            config = json.loads(initial.config.read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                raise ValueError("配置必须是 JSON 对象")
        except (OSError, ValueError) as error:
            parser.error(str(error))
    parser.add_argument("--port", type=int, default=config.get("port", 7862))
    parser.add_argument("--title", default=config.get("title", "任务控制台"))
    parser.add_argument("--performance-title", default=config.get("performance_title"))
    parser.add_argument("--state-dir", type=Path,
                        default=config.get("state_dir", Path.home() / ".local/share/experiment-console"))
    parser.add_argument("--cwd", default=config.get("cwd", str(Path.cwd())))
    parser.add_argument("--email-to", default=os.environ.get("EXPERIMENT_EMAIL_TO", config.get("email_to", "")))
    parser.add_argument("--shutdown-command", default=config.get("shutdown_command", ""))
    args = parser.parse_args()
    if not isinstance(args.title, str) or not args.title.strip():
        parser.error("标题必须是非空字符串")
    args.title = args.title.strip()
    if args.performance_title is not None:
        if not isinstance(args.performance_title, str) or not args.performance_title.strip():
            parser.error("性能页标题必须是非空字符串")
        args.performance_title = args.performance_title.strip()
    for key, env in (("smtp_config", "EXPERIMENT_SMTP_CONFIG"), ("notify_url", "EXPERIMENT_NOTIFY_URL"),
                     ("notify_source", "EXPERIMENT_NOTIFY_SOURCE"),
                     ("notify_workspace", "EXPERIMENT_NOTIFY_WORKSPACE")):
        if config.get(key):
            os.environ.setdefault(env, str(config[key]))
    os.environ.setdefault("EXPERIMENT_NOTIFY_SOURCE", f"{socket.gethostname()}:{args.port}")
    console = Console(args.state_dir.expanduser().resolve(), str(Path(args.cwd).expanduser().resolve()),
                      args.email_to, shlex.split(args.shutdown_command))
    console.title = args.title
    if args.config:
        console.settings_file = args.config.expanduser().resolve()
    try:
        settings = (json.loads(console.settings_file.read_text(encoding="utf-8"))
                    if console.settings_file.exists() else {})
        if args.config:
            settings = dict(settings, title=args.title, notify_source=console.notify_source,
                            shutdown_command=args.shutdown_command)
        console.apply_settings(settings)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(console, args.port, args.title, args.performance_title)) as server:
        for worker in (console.schedule, console.sample, console.clear_acknowledged_notifications, console.deliver_queue_resume_notices):
            threading.Thread(target=worker, daemon=True).start()
        print(f"{args.title} http://127.0.0.1:{args.port}", flush=True)
        def interrupt(*_args):
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, interrupt)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            console.close()


if __name__ == "__main__":
    main()
