"""Local files and identifiers shared by experiment console clients."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


TITLE_NUMBER = re.compile(r"^v([0-9]{1,10})([a-z]*)(?=\s|[·：:]|$)")
TASK_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")


def title_number(title):
    match = TITLE_NUMBER.match(title)
    return f"v{int(match[1]):02d}{match[2]}" if match else None


def read_object(path):
    with path.open(encoding="utf-8") as source:
        result = json.load(source)
    if not isinstance(result, dict):
        raise ValueError(f"文件必须包含 JSON 对象：{path}")
    return result


def add_connection_options(parser):
    parser.add_argument("--port", type=int, help="显式指定控制台端口")
    parser.add_argument("--config", type=Path, help="默认端口配置，亦可设置 EXPERIMENT_CONSOLE_CONFIG")


def resolve_port(port, config, *recorded_ports):
    candidates = [value for value in (port, *recorded_ports) if value is not None]
    if not candidates:
        source = config or os.environ.get("EXPERIMENT_CONSOLE_CONFIG")
        candidates = [read_object(Path(source).expanduser()).get("port", 7862) if source else 7862]
    if any(type(value) is not int or not 1 <= value <= 65535 for value in candidates):
        raise ValueError("控制台端口必须是 1 到 65535 之间的整数")
    if len(set(candidates)) != 1:
        raise ValueError("--port、领号凭证或入队回执记录的控制台端口不一致")
    return candidates[0]


def atomic_create(path, value):
    """Publish a complete private file, refusing even a dangling target symlink."""
    path = Path(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        os.unlink(name)


def require_available(path):
    if os.path.lexists(path):
        raise FileExistsError(f"文件已存在，保留原文件：{path}")
    if not path.parent.is_dir():
        raise FileNotFoundError(f"目录不存在：{path.parent}")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
