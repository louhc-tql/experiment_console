"""Optional fresh-process continuation for a completed download checkpoint."""
import json


def resume_command(marker):
    with marker.open('r', encoding='utf-8') as stream:
        text = stream.read(65537)
    if not text.strip():
        return None  # Legacy touch-only marker: explicit restart is required.
    if len(text) > 65536:
        raise ValueError('下载恢复入口过长')
    value = json.loads(text)
    command = value.get('resume_command') if isinstance(value, dict) else None
    if not isinstance(command, str) or not command.strip():
        raise ValueError('下载恢复入口必须是非空命令')
    return command.strip()
