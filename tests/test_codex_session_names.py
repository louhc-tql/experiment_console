import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from codex_session_names import CodexSessionNames


class CodexSessionNamesTest(unittest.TestCase):
    def test_queries_only_task_threads_and_refreshes_renamed_sessions(self):
        first = "11111111-1111-1111-1111-111111111111"
        second = "22222222-2222-2222-2222-222222222222"
        tasks = [{"codex_thread_id": first}, {"codex_thread_id": first}, {}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state_5.sqlite"
            with closing(sqlite3.connect(str(path))) as db:
                db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, name TEXT)")
                db.executemany("INSERT INTO threads VALUES (?, ?)", [(first, "Before"), (second, "Unrelated")])
                db.commit()
                names = CodexSessionNames(folder)
                with patch("codex_session_names.time.monotonic", return_value=100) as clock, \
                     patch.object(names, "read_names", wraps=names.read_names) as query:
                    self.assertEqual(names.lookup(tasks), {first: "Before"})
                    query.assert_called_once_with([first])
                    db.execute("UPDATE threads SET name = ? WHERE id = ?", ("After", first))
                    db.commit()
                    self.assertEqual(names.lookup(tasks), {first: "Before"})
                    self.assertEqual(names.revision, 1)
                    query.assert_called_once()
                    clock.return_value = 115
                    self.assertEqual(names.lookup(tasks), {first: "After"})
                    self.assertEqual(names.revision, 2)

    def test_missing_database_keeps_names_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            names = CodexSessionNames(folder)
            self.assertEqual(names.lookup([{"codex_thread_id": "11111111-1111-1111-1111-111111111111"}]), {})


if __name__ == "__main__":
    unittest.main()
