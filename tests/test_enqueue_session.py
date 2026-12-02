import io
import json
import os
import shlex
import sys
import unittest
from unittest.mock import patch

import enqueue_experiment as cli


OUTER = "11111111-1111-1111-1111-111111111111"
CHILD = "22222222-2222-2222-2222-222222222222"
EXPLICIT = "33333333-3333-3333-3333-333333333333"


class EnqueueSessionTests(unittest.TestCase):
    def test_link_resolution_does_not_change_subscription_thread(self):
        cases = [
            ({"CODEX_SESSION_ID": OUTER, "CODEX_THREAD_ID": CHILD}, [], OUTER),
            ({"CODEX_THREAD_ID": CHILD}, [], CHILD),
            ({"CODEX_SESSION_ID": "invalid", "CODEX_THREAD_ID": CHILD}, [], CHILD),
            ({"CODEX_SESSION_ID": OUTER, "CODEX_THREAD_ID": CHILD},
             ["--codex-thread-id", EXPLICIT], EXPLICIT),
        ]
        for env, options, expected in cases:
            with self.subTest(env=env, options=options):
                posts = []
                stdout = io.StringIO()

                def request(url, timeout):
                    if isinstance(url, str):
                        return io.StringIO('{"token":"test"}')
                    posts.append(json.loads(url.data))
                    return io.StringIO('{"ok":true,"task_id":"fixture"}')

                with patch.dict(os.environ, env, clear=True), \
                     patch.object(sys, "argv", ["enqueue", *options]), \
                     patch.object(sys, "stdin", io.StringIO("true")), \
                     patch.object(sys, "stdout", stdout), \
                     patch.object(cli, "urlopen", side_effect=request), \
                     patch.object(cli, "cache_token"), patch.object(cli, "subscribe") as subscribe:
                    self.assertEqual(cli.main(), 0)
                self.assertEqual(posts[0]["codex_thread_id"], expected)
                subscribe.assert_called_once_with(7862, "fixture", CHILD)
                command = shlex.split(json.loads(stdout.getvalue())["wait_command"])
                self.assertEqual(command[command.index("--session-id") + 1], CHILD)
