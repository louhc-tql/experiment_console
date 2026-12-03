#!/usr/bin/env python3
"""Reserve a console experiment number and save its private proof locally."""
import argparse
import json
import os
from pathlib import Path
import tempfile
from urllib.error import HTTPError

from experiment_files import atomic_create, read_object, require_available, title_number
from task_events import console_event_request


def reserve(args):
    output = args.output if args.output is not None else args.directory / "reservation.json"
    pending = output.with_name(output.name + ".pending")
    recovery = output.with_name(output.name + ".recovery")
    if output.is_file() and not output.is_symlink():
        proof = read_object(output)
        if (proof.get("port") == args.port and proof.get("request") == args.request
                and isinstance(proof.get("reservation_token"), str)):
            return output, proof["number"]
    require_available(output)
    if recovery.is_file() and not recovery.is_symlink():
        proof = read_object(recovery)
        if proof.get("port") != args.port or proof.get("request") != args.request:
            raise ValueError(f"恢复凭证与本次领号不符：{recovery}")
        atomic_create(output, proof)
        recovery.unlink()
        pending.unlink(missing_ok=True)
        return output, proof["number"]
    require_available(recovery)
    if os.path.lexists(pending):
        raise ValueError(f"先前领号结果未知，未再次领号。请核对控制台：{pending}")
    atomic_create(pending, {"port": args.port, "request": args.request})
    try:
        proof = console_event_request(args.port, "/api/experiment-numbers/reserve", 5,
                                      json.dumps(args.request).encode())
    except HTTPError as error:
        if error.code in (400, 403, 404):
            pending.unlink()
            raise ValueError(f"控制台拒绝领号（HTTP {error.code}）") from None
        raise ValueError(f"领号结果未知，未再次发送：{pending}") from None
    except (OSError, KeyError, ValueError):
        raise ValueError(f"领号结果未知，未再次发送：{pending}") from None
    number = proof.get("number") if isinstance(proof, dict) else None
    if (not isinstance(number, str) or title_number(number) != number
            or proof.get("ok") is not True or not isinstance(proof.get("reservation_token"), str)
            or not proof["reservation_token"]):
        raise ValueError(f"控制台未返回可确认的领号凭证，未再次发送：{pending}")
    # Retain a known proof if publishing the requested destination fails.
    local = {"ok": True, "number": number, "reservation_token": proof["reservation_token"],
             "port": args.port, "request": args.request}
    atomic_create(recovery, local)
    atomic_create(output, local)
    recovery.unlink()
    pending.unlink()
    return output, number


def reserve_under_root(args):
    # Each request gets its own journal so concurrent users can reserve from the same root.
    transaction = Path(tempfile.mkdtemp(prefix=".console-reserve-", dir=args.root))
    args.output = transaction / "reservation.json"
    try:
        proof, number = reserve(args)
    except (OSError, ValueError, KeyError):
        if not any(transaction.iterdir()):
            transaction.rmdir()
        raise
    directory = args.root / number
    destination = directory / "reservation.json"
    try:
        directory.mkdir()
        atomic_create(destination, read_object(proof))
    except OSError:
        raise ValueError(f"已领 {number}，目标目录或凭证未能发布。保留原目录及私有凭证：{proof}") from None
    proof.unlink()
    transaction.rmdir()
    return destination, number


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    names = parser.add_mutually_exclusive_group()
    names.add_argument("--minimum", type=int)
    names.add_argument("--number", help="显式预留带小写字母后缀的编号")
    outputs = parser.add_mutually_exclusive_group(required=True)
    outputs.add_argument("--output", type=Path, help="保存凭证的路径，父目录须存在")
    outputs.add_argument("--directory", "--experiment-dir", type=Path, help="在已有目录中保存 reservation.json")
    outputs.add_argument("--root", type=Path, help="领号后在已有根目录创建编号子目录及 reservation.json")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口必须在 1 到 65535 之间")
    if args.minimum is not None and not 1 <= args.minimum <= 10**9:
        parser.error("--minimum 必须在 1 到 10 亿之间")
    args.request = {"number": args.number} if args.number is not None else {"minimum": args.minimum or 1}
    try:
        output, number = reserve_under_root(args) if args.root else reserve(args)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"ok": True, "number": number, "reservation_file": str(output),
                      "experiment_dir": str(output.parent)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
