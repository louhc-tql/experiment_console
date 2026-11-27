import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]


class TaskEventClientTest(unittest.TestCase):
    def test_process_cache_rotation_and_session_ack(self):
        client_reads = []
        acknowledgements = []
        token = ['first']
        event = dict(task_id='job', event_id=3, status='completed')

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == '/api/state':
                    self.send_error(500, 'Notifications must not fetch state')
                    return
                if url.path == '/api/client':
                    client_reads.append(1)
                    value = {'token': token[0]}
                elif self.headers.get('X-Console-Token') != token[0]:
                    self.send_error(403)
                    return
                else:
                    after = int(parse_qs(url.query)['after'][0])
                    value = {'events': [event] if after < 3 else [], 'cursor': max(after, 3)}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(value).encode())

            def do_POST(self):
                if self.path != '/api/task-events/ack' or self.headers.get('X-Console-Token') != token[0]:
                    self.send_error(403)
                    return
                acknowledgements.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as home, ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                port = str(server.server_port)

                def run(script, *args, payload=None):
                    return subprocess.check_output(
                        [sys.executable, str(ROOT / script), '--port', port, *args],
                        env=dict(os.environ, HOME=home, CODEX_THREAD_ID='session'),
                        input=payload, text=True)

                run('task_events.py', '--subscribe', 'job')
                self.assertEqual(len(client_reads), 1)
                hook = 'codex_task_events_hook.py'
                for name in ('SessionStart', 'UserPromptSubmit'):
                    result = run(hook, '--event', name, payload='{"session_id":"session"}')
                    output = json.loads(result)['hookSpecificOutput']
                    self.assertEqual(output['hookEventName'], name)
                    notification, = json.loads(output['additionalContext'].split('\n', 1)[1])
                    ack_command = shlex.split(notification['ack_command'])
                self.assertEqual(len(client_reads), 1)
                token[0] = 'second'
                self.assertEqual(json.loads(run('task_events.py', 'job'))['events'], [event])
                self.assertEqual(len(client_reads), 2)
                self.assertEqual((Path(home) / '.cache/experiment-console' / ('token-' + port)).stat().st_mode & 0o777, 0o600)
                subprocess.check_output(
                    ack_command, cwd=home, text=True,
                    env=dict(os.environ, HOME=home, CODEX_THREAD_ID='different-session'),
                )
                self.assertEqual(acknowledgements, [{'task_id': 'job', 'cursor': 3}])
                self.assertEqual(json.loads(run('task_events.py', '--subscribe', 'job'))['events'], [])
                self.assertEqual(run(hook, payload='{"session_id":"session"}'), '')
            finally:
                server.shutdown()
                thread.join()
