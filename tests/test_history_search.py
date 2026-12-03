import json
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from task_console import Console, handler_for


class HistorySearchTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        folder = stack.enter_context(TemporaryDirectory())
        console = Console(Path(folder), folder, "")
        self.console = console
        self.addCleanup(console.lease.close)
        self.thread_id = "11111111-1111-4111-8111-111111111111"
        console.state["history"] = [
            dict(id="roi", name="v128 · ROI 区域评估", status="reviewed", note="前言" * 160 + " 显存 <b>ß 😀</b>"),
            dict(id="failure", name="重复实验", status="failed", command="python bench.py --stride 4",
                 cwd="/workspace/bench", detail="Input mismatch", codex_thread_id=self.thread_id),
            dict(id="done", name="ROI 对照", status="completed"),
        ]
        console.save()
        self.names = {self.thread_id: "Archived Session"}
        stack.enter_context(patch("task_console.CodexSessionNames.read_names", side_effect=lambda ids: dict(self.names)))
        server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *args: None)
        self.base = f"http://127.0.0.1:{server.server_port}"
        server.RequestHandlerClass = handler_for(console, server.server_port)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def get(self, path):
        with urlopen(self.base + path, timeout=3) as response:
            return json.load(response)

    def search(self, **params):
        return self.get("/api/history/search?" + urlencode(params))

    def ids(self, **params):
        return [item["task_id"] for item in self.search(**params)["results"]]

    def test_matching_scopes_and_order(self):
        self.assertEqual(self.ids(q=" roi "), ["roi", "done"])
        self.assertEqual(self.ids(q="显存"), ["roi"])
        self.assertEqual(self.ids(q="v128 显存"), ["roi"])
        self.assertEqual(self.ids(q="ROI 显存 不存在"), [])
        self.assertEqual(self.ids(q="sTrIdE"), ["failure"])
        self.assertEqual(self.ids(q="bench.py /workspace mismatch failure Archived"), ["failure"])
        self.assertEqual(self.ids(q=self.thread_id), ["failure"])
        self.assertEqual(self.ids(q="ROI", scope="note"), [])
        self.assertEqual(self.ids(q="显存", scope="name"), [])
        self.assertEqual(self.ids(q="ROI", status="reviewed"), ["roi"])
        self.assertEqual(self.ids(q="ROI", status="completed"), ["done"])
        self.assertEqual(self.ids(q=" "), ["roi", "failure", "done"])
        self.assertEqual(self.ids(status="failed"), ["failure"])

    def test_snippet_is_bounded_original_text_and_unicode_spans(self):
        result = self.search(q="v128 显存 ss 😀")
        hit = result["results"][0]
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(hit["matched_fields"], ["name", "note"])
        snippet = hit["snippet"]
        self.assertEqual(snippet["field"], "note")
        self.assertTrue(snippet["leading"])
        self.assertLessEqual(len(snippet["text"]), 132)
        self.assertIn("<b>", snippet["text"])
        self.assertEqual([snippet["text"][a:b] for a,b in snippet["marks"]], ["显存", "ß", "😀"])
        self.assertNotIn("snippet", self.search(q="v128")["results"][0])

    def test_revision_changes_only_for_history_and_its_names(self):
        initial = self.get("/api/state?view=metadata")
        self.assertTrue(initial["history_search_supported"])
        revision = initial["history_revision"]
        self.assertEqual(revision, self.search()["revision"])
        self.console.action(dict(action="submit", command="true"))
        self.console.samples.append(dict(at=1, gpu=[]))
        self.assertEqual(revision, self.get("/api/state?view=metadata")["history_revision"])
        self.console.action(dict(action="review", id="roi", note="新的评注"))
        self.assertEqual(self.ids(q="显存"), [])
        reviewed = self.search(q="新的评注")
        self.assertNotEqual(reviewed["revision"], revision)
        self.assertEqual(reviewed["matched"], 1)
        self.console.action(dict(action="delete_history", ids=["roi"]))
        deleted = self.search(q="新的评注")
        self.assertEqual((deleted["matched"], deleted["total"]), (0, 2))
        self.assertNotEqual(deleted["revision"], reviewed["revision"])
        self.names[self.thread_id] = "Updated Session"
        with patch("codex_session_names.time.monotonic", return_value=10**12):
            self.assertEqual(self.ids(q="updated"), ["failure"])
            self.assertNotEqual(self.search()["revision"], deleted["revision"])

    def test_query_validation(self):
        for path in ("?scope=unknown", "?status=running", "?q=a&q=b", "?q=" + "a" * 513):
            with self.assertRaises(HTTPError) as error:
                self.get("/api/history/search" + path)
            self.assertEqual(error.exception.code, 400)
