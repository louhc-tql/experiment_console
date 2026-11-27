"""Resolve names for console tasks from the local Codex metadata store."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time

from notification_routing import codex_thread_uri


class CodexSessionNames:
    def __init__(self, directory=None, ttl=15):
        home = directory or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        self.directory = Path(home).expanduser().resolve()
        self.ttl = ttl
        self.checked_at = float("-inf")
        self.ids = set()
        self.names = {}
        self.revision = 0

    def lookup(self, tasks):
        ids = set()
        for task in tasks:
            if not task or not task.get("codex_thread_id"):
                continue
            thread_id = task["codex_thread_id"]
            try:
                codex_thread_uri(thread_id)
            except ValueError:
                continue
            ids.add(thread_id.lower())

        now = time.monotonic()
        if ids == self.ids and now - self.checked_at < self.ttl:
            return self.names
        self.ids, self.checked_at = ids, now
        names = self.read_names(sorted(ids)) if ids else {}
        if names != self.names:
            self.names = names
            self.revision += 1
        return self.names

    def read_names(self, ids):
        databases = sorted(self.directory.glob("state_*.sqlite"), reverse=True,
                           key=lambda path: int(path.stem[6:]) if path.stem[6:].isdigit() else -1)
        for path in databases:
            try:
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
                    names = {}
                    for start in range(0, len(ids), 500):
                        batch = ids[start:start + 500]
                        placeholders = ",".join("?" for _ in batch)
                        rows = db.execute(
                            "SELECT id, name FROM threads WHERE id IN (" + placeholders + ")", batch)
                        names.update((key, value) for key, value in rows if value and value.strip())
                    return names
            except sqlite3.Error:
                continue
        return {}
