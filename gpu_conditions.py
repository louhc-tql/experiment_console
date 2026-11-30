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


def evaluate(condition, previous, gpu, wall, tick, max_gap):
    """Return transient progress and the triggering snapshot, if any."""
    progress = dict(satisfied=False, elapsed=0)
    if not gpu:
        return progress, None
    used, total = gpu.get("used"), gpu.get("total")
    if (type(used) not in (int, float) or type(total) not in (int, float)
            or not math.isfinite(used) or not math.isfinite(total) or not 0 <= used <= total or total <= 0):
        return progress, None
    free = gpu.get("free")
    if free is None:
        free = total - used
    if type(free) not in (int, float) or not 0 <= free <= total:
        return progress, None
    if condition.get("mode") == "gpu_idle":
        count = gpu.get("compute_processes")
        if type(count) is not int or count < 0:
            return progress, None
        progress["compute_processes"] = count
        satisfied = count == 0
    else:
        satisfied = free >= condition["minimum_mib"]
    progress.update(last_sample_at=wall, free_mib=free)
    if not satisfied:
        return progress, None
    prior = previous.get("last_tick")
    continuous = prior is not None and 0 < tick - prior <= max_gap
    since = previous["since"] if continuous else tick
    elapsed = tick - since
    progress.update(satisfied=True, elapsed=elapsed, since=since, last_tick=tick)
    if elapsed >= condition["duration"]:
        return progress, {**gpu, "free": free, "at": wall}
    return progress, None
