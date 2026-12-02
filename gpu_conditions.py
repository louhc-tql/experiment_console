"""Evaluate GPU recovery conditions from the shared resource sampler."""
import math


def gpu_condition(data, gpus=None, *, idle=False):
    index = data.get("gpu")
    minimum = data.get("minimum_mib")
    duration = data.get("duration", 15)
    if type(index) is not int or index < 0:
        raise ValueError("GPU 编号须为非负整数")
    target = next((gpu for gpu in gpus if gpu["index"] == index and gpu["total"] > 0), None) if gpus is not None else None
    if gpus is not None and target is None:
        raise ValueError("目标 GPU 无有效采样")
    if type(duration) not in (int, float) or not 0 <= duration < math.inf:
        raise ValueError("持续时间须为有限的非负秒数")
    result = dict(gpu=index, duration=duration)
    if not idle:
        if type(minimum) is not int or minimum <= 0 or (target and minimum > target["total"]):
            raise ValueError("最低可用显存须大于零且不超过 GPU 总显存")
        result["minimum_mib"] = minimum
    return result


def read_gpu_sample(condition, gpu):
    """Return normalized readings for a valid shared sample."""
    if not gpu:
        return None
    used, total = gpu.get("used"), gpu.get("total")
    if (type(used) not in (int, float) or type(total) not in (int, float)
            or not math.isfinite(used) or not math.isfinite(total) or not 0 <= used <= total or total <= 0):
        return None
    free = gpu.get("free")
    if free is None:
        free = total - used
    if type(free) not in (int, float) or not 0 <= free <= total:
        return None
    readings = {"free_mib": free}
    if condition["mode"] == "gpu_idle":
        count = gpu.get("compute_processes")
        if type(count) is not int or count < 0:
            return None
        readings["compute_processes"] = count
    return readings


def evaluate(condition, previous, gpu, wall, tick, max_gap):
    """Return condition timing and a snapshot only at the trigger point."""
    progress = dict(satisfied=False, elapsed=0)
    readings = read_gpu_sample(condition, gpu)
    if readings is None:
        return progress, None
    satisfied = (readings["compute_processes"] == 0 if condition["mode"] == "gpu_idle"
                 else readings["free_mib"] >= condition["minimum_mib"])
    if not satisfied:
        return progress, None
    prior = previous.get("last_tick")
    continuous = prior is not None and 0 < tick - prior <= max_gap
    since = previous["since"] if continuous else tick
    elapsed = tick - since
    progress.update(satisfied=True, elapsed=elapsed, since=since, last_tick=tick)
    if elapsed >= condition["duration"]:
        return progress, {**gpu, "free": readings["free_mib"], "at": wall}
    return progress, None
