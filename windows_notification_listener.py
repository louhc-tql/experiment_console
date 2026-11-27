#!/usr/bin/env python3
"""Loopback HTTP listener that turns remote experiment messages into Windows Toasts."""
from __future__ import annotations

import argparse
import base64
import re
import subprocess
import xml.etree.ElementTree as ET
import ctypes
import json
import os
import sys
import time
from threading import Lock, Timer
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if os.name == "nt":
    import winreg

from notification_routing import codex_thread_uri, focus_selector, focus_uri, matching_window

DEFAULT_PORT = 48765
MAX_BODY_BYTES = 64 * 1024
FOCUS_PROTOCOL = "lrad-vscode-focus"
CODEX_FOCUS_PROTOCOL = "lrad-codex-focus"


def _focus_existing_window(selector: str, executable: str) -> bool:
    if os.name != "nt":
        return False

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    process_query_limited_information = 0x1000
    windows: list[tuple[int, str]] = []

    user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]

    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    @enum_proc_type
    def enum_proc(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process = kernel32.OpenProcess(process_query_limited_information, False, pid.value)
        if not process:
            return True
        try:
            size = ctypes.c_ulong(32768)
            path_buffer = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(
                process, 0, path_buffer, ctypes.byref(size)
            ) and Path(path_buffer.value).name.lower() == executable:
                length = user32.GetWindowTextLengthW(hwnd)
                if length:
                    title = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, title, len(title))
                    windows.append((int(hwnd), title.value))
        finally:
            kernel32.CloseHandle(process)
        return True

    user32.EnumWindows(enum_proc, 0)
    hwnd = matching_window(windows, selector)
    if hwnd is None:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(user32.SetForegroundWindow(hwnd))


def _register_focus_protocol(protocol=FOCUS_PROTOCOL, flag="--focus-vscode") -> None:
    if os.name != "nt":
        return
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else Path(sys.executable)
    script = Path(__file__).resolve()
    command = f'"{launcher}" "{script}" {flag} "%1"'
    protocol_key = rf"Software\Classes\{protocol}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, protocol_key) as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, "URL:LRAD Window Focus")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, protocol_key + r"\shell\open\command"
    ) as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, command)


APP_ID = "LRAD Experiment Monitor"
TOAST_GROUP = "experiments"
MIN_VISIBLE_SECONDS = 10


def _powershell(script):
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        error = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(error[-1200:] or f"PowerShell exited with code {result.returncode}")


def _windows_toast(title, message, workspace, codex_uri, notification_id):
    vscode_uri = focus_uri(FOCUS_PROTOCOL, workspace)
    root = ET.Element("toast", activationType="protocol", launch=vscode_uri,
                      duration="long", scenario="reminder")
    binding = ET.SubElement(ET.SubElement(root, "visual"), "binding", template="ToastGeneric")
    for text in (title, message):
        ET.SubElement(binding, "text").text = text
    actions = ET.SubElement(root, "actions")
    if codex_uri:
        ET.SubElement(actions, "action", activationType="protocol", content="打开 Codex",
                      arguments=focus_uri(CODEX_FOCUS_PROTOCOL, codex_uri.rsplit("/", 1)[-1]))
    ET.SubElement(actions, "action", activationType="protocol", content="切到 VS Code", arguments=vscode_uri)
    ET.SubElement(actions, "action", activationType="system", content="关闭", arguments="dismiss")
    xml = base64.b64encode(ET.tostring(root, encoding="utf-8")).decode("ascii")
    _powershell(f"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] | Out-Null
$doc = New-Object Windows.Data.Xml.Dom.XmlDocument
$doc.LoadXml([System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{xml}')))
$toast = [Windows.UI.Notifications.ToastNotification]::new($doc)
$toast.Tag = '{notification_id}'
$toast.Group = '{TOAST_GROUP}'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show($toast)
""")


def _remove_toast(notification_id):
    _powershell(f"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] | Out-Null
[Windows.UI.Notifications.ToastNotificationManager]::History.Remove('{notification_id}', '{TOAST_GROUP}', '{APP_ID}')
""")


def route_text(value):
    if not isinstance(value, str) or len(value) > 200 or (value and not value.isprintable()):
        raise ValueError("Invalid source or workspace")
    return value.strip()


def make_handler(token: str | None, console_only: bool, routes=None):
    routes = routes or {}
    visible_until = {}
    visibility_lock = Lock()
    scheduled_clears = set()

    def visibility_deadline(notification_id, shown=False):
        with visibility_lock:
            now = time.monotonic()
            for expired in [key for key, deadline in visible_until.items() if deadline <= now]:
                del visible_until[expired]
            if shown:
                visible_until[notification_id] = now + MIN_VISIBLE_SECONDS
            return visible_until.get(notification_id, now)

    def clear_later(notification_id, attempt=1):
        try:
            if not console_only:
                _remove_toast(notification_id)
        except Exception as error:
            print(f"notification clear error ({notification_id}): {error}", file=sys.stderr, flush=True)
            if attempt < 3:
                timer = Timer(2 ** attempt, clear_later, args=(notification_id, attempt + 1))
                timer.daemon = True
                timer.start()
                return
        with visibility_lock:
            scheduled_clears.discard(notification_id)

    def schedule_clear(notification_id):
        deadline = visibility_deadline(notification_id)
        with visibility_lock:
            if notification_id in scheduled_clears:
                return True
            delay = deadline - time.monotonic()
            if delay <= 0:
                return False
            scheduled_clears.add(notification_id)
            timer = Timer(delay, clear_later, args=(notification_id,))
            timer.daemon = True
            timer.start()
            return True

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: dict) -> None:
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            if self.path != "/health":
                self._reply(404, {"ok": False})
                return
            self._reply(200, {"ok": True})

        def do_POST(self) -> None:
            if self.path != "/notify":
                self._reply(404, {"ok": False})
                return
            if token and self.headers.get("X-Notify-Token") != token:
                self._reply(403, {"ok": False, "error": "invalid token"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > MAX_BODY_BYTES:
                    raise ValueError("invalid request size")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if payload.get("action") == "clear":
                    notification_id = payload.get("notification_id")
                    if not isinstance(notification_id, str) or not re.fullmatch(r"[a-f0-9]{16}", notification_id):
                        raise ValueError("Invalid notification ID")
                    if schedule_clear(notification_id):
                        self._reply(200, {"ok": True})
                        return
                    if not console_only:
                        _remove_toast(notification_id)
                    self._reply(200, {"ok": True})
                    return
                notification_id = payload.get("notification_id", uuid4().hex[:16])
                if not isinstance(notification_id, str) or not re.fullmatch(r"[a-f0-9]{16}", notification_id):
                    raise ValueError("Invalid notification ID")
                title = str(payload["title"])[:200]
                message = str(payload["message"])[:2000]
                status = str(payload.get("status", "info"))
                prefix = {"completed": "✓", "failed": "✗", "interrupted": "!"}.get(status, "i")
                source = route_text(payload.get("source", ""))
                workspace = routes.get(source) or route_text(payload.get("workspace", ""))
                thread_id = payload.get("codex_thread_id")
                codex_uri = codex_thread_uri(thread_id) if thread_id else ""
                if source:
                    title = f"[{source}] {title}"[:200]
                print(f"[{status}] {title}: {message}", flush=True)
                if not console_only:
                    if os.name != "nt":
                        raise RuntimeError("Windows Toast requires Windows; use --console-only for testing")
                    _windows_toast(f"{prefix} {title}", message, workspace, codex_uri, notification_id)
                visibility_deadline(notification_id, shown=True)
                self._reply(200, {"ok": True, "notification_id": notification_id})
            except Exception as error:
                print(f"notification error: {error}", file=sys.stderr, flush=True)
                self._reply(400, {"ok": False, "error": str(error)})

        def log_message(self, format: str, *args) -> None:
            return

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--console-only", action="store_true")
    parser.add_argument("--routes", type=Path, help="JSON mapping from source ID to unique VS Code window title text")
    parser.add_argument("--focus-vscode", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--focus-codex", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("activation_uri", nargs="?", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.focus_vscode:
        try:
            selector = focus_selector(FOCUS_PROTOCOL, args.activation_uri)
        except ValueError:
            return
        _focus_existing_window(selector, "code.exe")
        return
    if args.focus_codex:
        if os.name != "nt":
            return
        try:
            thread_id = focus_selector(CODEX_FOCUS_PROTOCOL, args.activation_uri)
            os.startfile(codex_thread_uri(thread_id))
        except (ValueError, OSError):
            return
        # A cold launch can take longer than a focus request against an open app.
        for _ in range(15):
            if _focus_existing_window("", "codex.exe"):
                break
            time.sleep(0.2)
        return
    routes = {}
    if args.routes:
        try:
            data = json.loads(args.routes.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("Routes must be a JSON object")
            routes = {route_text(key): route_text(value) for key, value in data.items()}
            if not all(key and value for key, value in routes.items()):
                raise ValueError("Route keys and values must be nonempty")
        except (OSError, ValueError) as error:
            parser.error(str(error))
    _register_focus_protocol()
    _register_focus_protocol(CODEX_FOCUS_PROTOCOL, "--focus-codex")
    token = os.environ.get("EXPERIMENT_NOTIFY_TOKEN")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(token, args.console_only, routes))
    print(f"Listening on http://127.0.0.1:{args.port}; Ctrl+C to stop", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
