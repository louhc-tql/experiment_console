"""Scheduling policy for checkpointable, idle-time main-slot tasks.

No process signals or service-specific commands belong here. A background task
uses the same save capability/result protocol as an ordinary resumable task.
"""


def validate_background(value, download_first=False):
    if not isinstance(value, bool):
        raise ValueError('空闲任务标志须为布尔值')
    if value and download_first:
        raise ValueError('空闲任务仅支持主执行槽，不能使用下载交接')
    return value


def next_main_index(queue):
    """FIFO within each class; ordinary work always precedes idle-time work."""
    first_background = None
    for index, task in enumerate(queue):
        if task.get('queue_held'):
            continue
        if not task.get('background'):
            return index
        if first_background is None:
            first_background = index
    return first_background


def should_yield(task, queue, paused=False):
    return bool(task and task.get('background') and task.get('status') == 'running'
                and task.get('save_hint') and not paused
                and any(not other.get('background') and not other.get('queue_held') for other in queue))


def resume_task(task):
    """Create a fresh run record, retaining identity and scheduling policy only."""
    copy = {key: task.get(key, '') for key in
            ('id', 'name', 'command', 'cwd', 'stderr')}
    copy.update(command=task.get('resume_command') or task['command'],
                save_hint='', download='', download_first=False,
                pause_on_failure=task.get('pause_on_failure', False),
                background=task.get('background', False), maintenance=task.get('maintenance', False))
    if task.get('maintenance_run_ids'):
        copy['maintenance_run_ids'] = list(task['maintenance_run_ids'])
    for key in ('yield_count', 'last_yield_run_id', 'codex_thread_id', 'queue_held', 'queue_resume_at'):
        if key in task:
            copy[key] = task[key]
    return copy
