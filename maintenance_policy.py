"""Lifecycle and bounded cleanup for explicitly marked maintenance tasks."""
import re
import shutil
from pathlib import Path


def validate_maintenance(value):
    if not isinstance(value, bool):
        raise ValueError('维护任务标志须为布尔值')
    return value


def remember_run(task):
    if not task.get('maintenance'):
        return
    run = task.get('run_id')
    if run and run not in task.setdefault('maintenance_run_ids', []):
        task['maintenance_run_ids'].append(run)


def purge_runs(directory, task):
    """Remove only owned run directories; never follow symlinks or stderr paths."""
    runs = Path(directory) / 'runs'
    ids = list(dict.fromkeys([*task.get('maintenance_run_ids', []), task.get('run_id')]))
    if not all(isinstance(run, str) and re.fullmatch(r'[0-9a-f]{32}', run) for run in ids):
        raise ValueError('无效维护任务运行目录，拒绝清理')
    # Older versions record background handoffs as linked task-result files.
    for run in ids:
        record = runs / run / 'task-result.json'
        if record.is_file() and not (runs / run).is_symlink():
            import json
            previous = json.loads(record.read_text())
            if previous.get('id') == task['id']:
                prior = previous.get('last_yield_run_id')
                if prior and prior not in ids:
                    if not isinstance(prior, str) or not re.fullmatch(r'[0-9a-f]{32}', prior):
                        raise ValueError('无效维护任务续跑目录，拒绝清理')
                    ids.append(prior)
    # Keep the current run's diagnostic files until older cleanup succeeds.
    current = task.get('run_id')
    ids = [run for run in ids if run != current] + [current]
    for run in ids:
        path = runs / run
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
