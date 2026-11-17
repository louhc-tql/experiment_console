"""Reorder pending work without changing slot or scheduling class."""


def move_pending(state, task_id, direction):
    """Move one task relative to peers in its current pending class.

    Caller holds the console lock. Active/history tasks are never considered;
    parked download handoffs retain the original task object and process state.
    """
    if not isinstance(task_id, str) or not task_id:
        raise ValueError('缺少等待任务ID')
    if not isinstance(direction, str) or direction not in ('first', 'up', 'down', 'last'):
        raise ValueError('排序方向须为 first、up、down 或 last')
    for name in ('queue', 'downloads'):
        queue = state[name]
        source = next((i for i, task in enumerate(queue) if task['id'] == task_id), None)
        if source is None:
            continue
        task = queue[source]
        background = bool(task.get('background', False))
        positions = [i for i, other in enumerate(queue)
                     if name == 'downloads' or bool(other.get('background', False)) == background]
        peers = [queue[i] for i in positions]
        rank = positions.index(source)
        target = {'first': 0, 'up': max(0, rank - 1),
                  'down': min(len(peers) - 1, rank + 1), 'last': len(peers) - 1}[direction]
        if target != rank:
            peers.insert(target, peers.pop(rank))
            for index, peer in zip(positions, peers):
                queue[index] = peer
        return
    raise ValueError('只允许调整等待中的任务；该任务可能已经开始或退出，请刷新队列')
