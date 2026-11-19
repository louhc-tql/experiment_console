#!/usr/bin/env python3
"""Loopback HTTP listener that turns remote experiment messages into Windows Toasts."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

if os.name == "nt":
    import winreg

from notification_routing import focus_selector, focus_uri, matching_window

DEFAULT_PORT = 48765
MAX_BODY_BYTES = 64 * 1024
FOCUS_PROTOCOL = "lrad-vscode-focus"


def _focus_existing_vscode(selector: str) -> bool:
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
            ) and Path(path_buffer.value).name.lower() == "code.exe":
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


def _register_focus_protocol() -> None:
    if os.name != "nt":
        return
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else Path(sys.executable)
    script = Path(__file__).resolve()
    command = f'"{launcher}" "{script}" --focus-vscode "%1"'
    protocol_key = rf"Software\Classes\{FOCUS_PROTOCOL}"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, protocol_key) as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, "URL:LRAD VS Code Focus")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(
        winreg.HKEY_CURRENT_USER, protocol_key + r"\shell\open\command"
    ) as key:
        winreg.SetValueEx(key, None, 0, winreg.REG_SZ, command)


def _windows_toast(title: str, message: str, workspace: str) -> None:
    import winotify
    # Keep the reminder visible until dismissed.
    winotify.TEMPLATE = winotify.TEMPLATE.replace(
        '<toast {launch} duration="{duration}">',
        '<toast {launch} duration="{duration}" scenario="reminder">',
    )
    toast = winotify.Notification(
        app_id="LRAD Experiment Monitor",
        title=title,
        msg=message,
        duration="long",
        launch=focus_uri(FOCUS_PROTOCOL, workspace),
    )
    toast.actions.append(
        '<action activationType="system" arguments="dismiss" content="关闭" />'
    )
    toast.show()


def route_text(value):
    if not isinstance(value, str) or len(value) > 200 or (value and not value.isprintable()):
        raise ValueError("Invalid source or workspace")
    return value.strip()


def make_handler(token: str | None, console_only: bool, routes=None):
    routes = routes or {}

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
                title = str(payload["title"])[:200]
                message = str(payload["message"])[:2000]
                status = str(payload.get("status", "info"))
                prefix = {"completed": "✓", "failed": "✗", "interrupted": "!"}.get(status, "i")
                source = route_text(payload.get("source", ""))
                workspace = routes.get(source) or route_text(payload.get("workspace", ""))
                if source:
                    title = f"[{source}] {title}"[:200]
                print(f"[{status}] {title}: {message}", flush=True)
                if not console_only:
                    if os.name != "nt":
                        raise RuntimeError("Windows Toast requires Windows; use --console-only for testing")
                    _windows_toast(f"{prefix} {title}", message, workspace)
                self._reply(200, {"ok": True})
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
    parser.add_argument("activation_uri", nargs="?", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.focus_vscode:
        try:
            selector = focus_selector(FOCUS_PROTOCOL, args.activation_uri)
        except ValueError:
            return
        _focus_existing_vscode(selector)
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
