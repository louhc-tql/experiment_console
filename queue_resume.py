"""Validation and process-sample parsing for one-shot global queue resume."""
from collections import defaultdict
import re

from gpu_conditions import gpu_condition

GPU_MODES = frozenset({"gpu_idle", "gpu_memory"})


def validate_condition(value, *, now=None, gpus=None):
    if not isinstance(value, dict):
        raise ValueError("恢复条件须为对象")
    mode = value.get("mode")
    if mode == "manual":
        return {"mode": "manual"}
    if mode == "time":
        at = value.get("at")
        if type(at) not in (int, float) or not 0 < at <= 253402300799 or (now is not None and at <= now):
            raise ValueError("请选择未来的恢复时间")
        return {"mode": mode, "at": at}
    if mode in GPU_MODES:
        return dict(mode=mode, **gpu_condition(value, gpus, idle=mode == "gpu_idle"))
    raise ValueError("无效的队列恢复模式")


def compute_counts(output, gpu_uuids):
    """Count unique detectable compute PIDs per physical GPU; reject incomplete output."""
    counts = defaultdict(set)
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = [part.strip() for part in line.split(",")]
        if len(fields) != 2:
            raise ValueError("GPU 计算进程采样无效")
        gpu, pid = fields
        if gpu not in gpu_uuids or not re.fullmatch(r"[1-9][0-9]*", pid):
            raise ValueError("GPU 计算进程采样不完整")
        counts[gpu].add(pid)
    return {gpu: len(counts[gpu]) for gpu in gpu_uuids}
