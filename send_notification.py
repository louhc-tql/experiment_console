#!/usr/bin/env python3
"""Send an experiment notification to the Windows listener."""

import argparse
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def notification_request(body, url=None):
    url = url or os.environ.get("EXPERIMENT_NOTIFY_URL", "http://127.0.0.1:48765/notify")
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    if len(payload) > 64 * 1024:
        raise ValueError("notification exceeds the listener's 64 KiB limit")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    token = os.environ.get("EXPERIMENT_NOTIFY_TOKEN")
    if token:
        headers["X-Notify-Token"] = token
    with urlopen(Request(url, data=payload, headers=headers, method="POST"), timeout=5) as response:
        result = json.load(response)
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise ValueError("listener did not acknowledge the notification")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("title")
    parser.add_argument("message")
    parser.add_argument("--status", default="info")
    parser.add_argument(
        "--url",
        default=os.environ.get("EXPERIMENT_NOTIFY_URL", "http://127.0.0.1:48765/notify"),
        help="Full notification endpoint URL",
    )
    parser.add_argument("--source", default=os.environ.get("EXPERIMENT_NOTIFY_SOURCE", ""))
    parser.add_argument("--workspace", default=os.environ.get("EXPERIMENT_NOTIFY_WORKSPACE", ""))
    parser.add_argument("--codex-thread-id")
    args = parser.parse_args()

    body = {"title": args.title, "message": args.message, "status": args.status}
    if args.source:
        body["source"] = args.source
    if args.workspace:
        body["workspace"] = args.workspace
    if args.codex_thread_id:
        body["codex_thread_id"] = args.codex_thread_id
    try:
        notification_request(body, args.url)
    except HTTPError as error:
        print(f"Notification failed (HTTP {error.code}): {error.reason}", file=sys.stderr)
        return 1
    except (URLError, OSError, ValueError) as error:
        print(f"Notification failed: {error}", file=sys.stderr)
        return 1

    print("Notification accepted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
