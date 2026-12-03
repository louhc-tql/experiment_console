"""Lightweight matching of saved console history."""
from bisect import bisect_left, bisect_right

FIELDS = ("name", "note", "command", "cwd", "id", "codex_thread_id", "detail")
SNAPSHOT_FIELDS = (*FIELDS, "status")
SESSION_ID_INDEX = FIELDS.index("codex_thread_id")
STATUSES = ("completed", "reviewed", "failed", "cancelled", "saved")


def snapshot(history):
    return tuple(tuple(value if isinstance(value := task.get(key), str) else ""
                       for key in SNAPSHOT_FIELDS) for task in history)


def snippet(text, terms):
    """Return bounded plain text and highlight spans over original characters."""
    folded = text.casefold()
    first = min(folded.index(term) for term in terms)
    offsets = [0]
    for char in text:
        offsets.append(offsets[-1] + len(char.casefold()))
    center = bisect_right(offsets, first) - 1
    start = max(0, center - 36)
    end = min(len(text), start + 132)
    marked = [False] * (end - start)
    for term in terms:
        cursor = offsets[start]
        while 0 <= (match := folded.find(term, cursor)) < offsets[end]:
            lo = bisect_right(offsets, match) - 1
            hi = min(end, bisect_left(offsets, match + len(term)))
            marked[lo-start:hi-start] = [True] * (hi - lo)
            cursor = match + len(term)
    spans = []
    for index, mark in enumerate(marked):
        if mark:
            if index and marked[index - 1]:
                spans[-1][1] = index + 1
            else:
                spans.append([index, index + 1])
    return dict(text=text[start:end], marks=spans, leading=start > 0, trailing=end < len(text))


def search(rows, names, query, scope, status):
    terms = tuple(dict.fromkeys(query.casefold().split()))
    results = []
    for row in rows:
        fields = dict(zip(SNAPSHOT_FIELDS, row))
        current_status = fields.pop("status")
        if status and current_status != status:
            continue
        fields["codex_session_name"] = names.get(fields["codex_thread_id"].lower(), "")
        if scope != "all":
            fields = {scope: fields[scope]}
        matches = {key: [term for term in terms if term in folded]
                   for key, text in fields.items() if (folded := text.casefold())}
        if not all(any(term in hits for hits in matches.values()) for term in terms):
            continue
        hit_fields = [key for key, hits in matches.items() if hits]
        result = dict(task_id=row[FIELDS.index("id")], matched_fields=hit_fields)
        for key in ("note", "detail", "command", "cwd", "codex_session_name", "codex_thread_id", "id"):
            if matches.get(key):
                result["snippet"] = dict(field=key, **snippet(fields[key], matches[key]))
                break
        results.append(result)
    return dict(total=len(rows), matched=len(results), results=results)
