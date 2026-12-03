import concurrent.futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]
SECRET = "test-reservation-secret"


class FileWorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.lock = threading.Lock()
        self.reservations = {}
        self.submissions = {}
        self.events = []
        self.acks = []
        self.send_count = 0
        self.next_number = 42
        self.drop = None
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, value, code=200):
                data = json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/api/client" or url.query == "view=client":
                    return self.respond({"token": "client-capability", "experiment_numbers_supported": True})
                if url.path == "/api/state":
                    return self.respond({"active": {}, "history": [], "downloads": [],
                                         "queue": list(fixture.submissions.values())})
                if url.path == "/api/queue-resume":
                    return self.respond({"paused": False})
                params = parse_qs(url.query)
                if url.path == "/api/task-status":
                    task_id, = params["task_id"]
                    task = next(t for t in fixture.submissions.values() if t["id"] == task_id)
                    return self.respond({"task_id": task_id, "location": "queue", "slot": "main",
                                         "name": task["name"], "scheduling": {"position": 1}})
                if url.path != "/api/task-events":
                    return self.respond({}, 404)
                after = int(params.get("after", ["0"])[0])
                items = [e for e in fixture.events
                         if e["event_id"] > after and e["task_id"] in params.get("task_id", [])]
                return self.respond({"events": items, "cursor": items[-1]["event_id"] if items else after})

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers.get("X-Console-Token") != "client-capability":
                    return self.respond({}, 403)
                with fixture.lock:
                    if self.path.endswith("/reserve"):
                        number = payload.get("number", f"v{fixture.next_number}")
                        fixture.next_number += 1
                        fixture.reservations[number] = None
                        if fixture.drop == "reserve":
                            self.close_connection = True
                            return
                        return self.respond({"ok": True, "number": number, "reservation_token": SECRET})
                    if self.path.endswith("/verify"):
                        number = payload["number"]
                        if number not in fixture.reservations or payload["reservation_token"] != SECRET:
                            return self.respond({}, 400)
                        return self.respond({"ok": True, "number": number, "task_id": fixture.reservations[number]})
                    if self.path.endswith("/ack"):
                        fixture.acks.append(payload)
                        return self.respond({"ok": True})
                    fixture.send_count += 1
                    if fixture.drop == "submit-unbound":
                        self.close_connection = True
                        return
                    number = payload["name"].split()[0]
                    if fixture.reservations[number]:
                        return self.respond({}, 400)
                    identity = f"job-{fixture.send_count}"
                    fixture.reservations[number] = identity
                    fixture.submissions[identity] = {"id": identity, "name": payload["name"],
                                                     "command": payload["command"].strip(), "cwd": payload["cwd"]}
                    if fixture.drop == "submit-bound":
                        self.close_connection = True
                        return
                    return self.respond({"ok": True, "task_id": identity})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    @property
    def port(self):
        return str(self.server.server_port)

    def cli(self, command, *options, env_session="original-thread", code=0, default_port=True, config=None):
        argv = [sys.executable, str(ROOT / f"{command}.py")]
        if default_port:
            argv += ["--port", self.port]
        env = dict(os.environ, HOME=str(self.directory), CODEX_THREAD_ID=env_session)
        env.pop("EXPERIMENT_CONSOLE_CONFIG", None)
        if config is not None:
            env["EXPERIMENT_CONSOLE_CONFIG"] = str(config)
        result = subprocess.run([*argv, *map(str, options)], input="", text=True, capture_output=True,
                                env=env,
                                cwd=self.directory, timeout=15)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        return result

    def prepare(self, suffix="v42a"):
        result = self.cli("reserve_experiment", "--number", suffix, "--root", self.directory)
        directory = Path(json.loads(result.stdout)["experiment_dir"])
        (directory / "launch.sh").write_text(f"# task: {suffix} · Fixture\n# cwd: {directory}\ntrue\n")
        return directory

    def test_port_defaults_to_config_then_follows_the_task_records(self):
        config = self.directory / "console.json"
        config.write_text(json.dumps({"port": int(self.port)}))
        other = self.directory / "other.json"
        other.write_text(json.dumps({"port": True}))
        reserved = self.cli("reserve_experiment", "--root", self.directory, "--number", "v42a",
                            "--config", config, default_port=False, config=other)
        directory = Path(json.loads(reserved.stdout)["experiment_dir"])
        (directory / "launch.sh").write_text(f"# task: v42a · Fixture\n# cwd: {directory}\ntrue\n")
        self.cli("enqueue_experiment", "--experiment-dir", directory, "--port", "1",
                 code=2, default_port=False, config=config)
        reply = json.loads(self.cli("enqueue_experiment", "--experiment-dir", directory,
                                    default_port=False, config=other).stdout)
        self.assertEqual(reply["port"], int(self.port))
        status = self.cli("task_events", "--experiment-dir", directory, "--status",
                          default_port=False, config=other)
        self.assertEqual(json.loads(status.stdout)["task_id"], reply["task_id"])
        self.cli("task_events", "--port", "1", "--experiment-dir", directory, "--status",
                 code=1, default_port=False, config=config)
        response = self.cli("queue_control", "status", config=config, default_port=False)
        self.assertEqual(json.loads(response.stdout), {"paused": False})
        self.cli("queue_control", "status", config=other, default_port=False, code=1)
        self.cli("queue_control", "status", config=other)

    def test_file_workflow_and_saved_ack_uses_original_session(self):
        directory = self.prepare()
        proof = directory / "reservation.json"
        self.assertEqual(proof.stat().st_mode & 0o777, 0o600)
        # A receipt-only wait keeps the session that first submitted the task.
        reply = json.loads(self.cli("enqueue_experiment", "--experiment-dir", directory).stdout)
        stamp = (directory / "console-receipt.json").read_bytes()
        self.assertEqual(reply["session_id"], "original-thread")
        self.assertEqual(json.loads(self.cli("enqueue_experiment", "--experiment-dir", directory).stdout), reply)
        self.assertEqual(self.send_count, 1)
        self.assertEqual((directory / "console-receipt.json").read_bytes(), stamp)
        status = self.cli("task_events", "--experiment-dir", directory, "--status", default_port=False)
        self.assertEqual(json.loads(status.stdout)["scheduling"], {"position": 1})
        result = directory / "console-event.json"
        self.cli("task_events", "--experiment-dir", directory, "--expect-status", "completed",
                 default_port=False, code=3)
        self.assertFalse(result.exists())
        event = {"task_id": reply["task_id"], "event_id": 6, "status": "completed"}
        self.events.append(event)
        saved = self.cli("task_events", "--experiment-dir", directory, "--expect-status", "completed",
                         default_port=False, env_session="different-thread")
        self.assertEqual(json.loads(saved.stdout), {"events": [event], "cursor": 6})
        self.assertEqual(json.loads(result.read_text()), json.loads(saved.stdout))
        self.assertFalse(self.acks)
        self.cli("task_events", "--experiment-dir", directory, "--ack-saved",
                 default_port=False, env_session="different-thread")
        self.assertEqual(self.acks, [{"task_id": reply["task_id"], "cursor": 6}])
        subscribed = self.cli("task_events", "--receipt", directory / "console-receipt.json", default_port=False)
        self.assertEqual(json.loads(subscribed.stdout)["events"], [])

    def test_bind_then_drop_recovers_without_posting_twice(self):
        directory = self.prepare()
        self.drop = "submit-bound"
        self.cli("enqueue_experiment", "--experiment-dir", directory, code=1)
        pending = directory / "console-receipt.json.pending"
        self.assertTrue(pending.exists())
        self.assertNotIn(SECRET, pending.read_text())
        receipt = json.loads(self.cli("enqueue_experiment", "--experiment-dir", directory,
                                      env_session="resumed-thread").stdout)
        self.assertEqual(receipt["task_id"], "job-1")
        self.assertEqual(receipt["session_id"], "original-thread")
        self.assertEqual(self.send_count, 1)
        self.assertFalse(pending.exists())

    def test_unconfirmed_submit_and_conflicting_files_never_repost(self):
        directory = self.prepare()
        self.drop = "submit-unbound"
        self.cli("enqueue_experiment", "--experiment-dir", directory, code=1)
        self.cli("enqueue_experiment", "--experiment-dir", directory, code=1)
        self.assertEqual(self.send_count, 1)
        file = directory / "launch.sh"
        file.write_text(f"# task: v99 · Wrong number\n# cwd: {directory}\ntrue\n")
        self.cli("enqueue_experiment", "--experiment-dir", directory, code=2)
        file.write_text(f"# task: v42a · Changed request\n# cwd: {directory}\ntrue\n")
        self.cli("enqueue_experiment", "--experiment-dir", directory, code=1)
        marker = directory / "console-receipt.json"
        marker.write_text("existing bytes")
        self.cli("enqueue_experiment", "--experiment-dir", directory, code=1)
        self.assertEqual(marker.read_text(), "existing bytes")
        self.assertEqual(self.send_count, 1)

    def test_reserve_root_concurrent_and_existing_directory(self):
        with concurrent.futures.ThreadPoolExecutor(2) as worker:
            results = list(worker.map(lambda _: self.cli("reserve_experiment", "--root", self.directory), range(2)))
        numbers = {json.loads(result.stdout)["number"] for result in results}
        self.assertEqual(numbers, {"v42", "v43"})
        occupied = self.directory / "v44"
        occupied.mkdir()
        (occupied / "reservation.json").write_text("original")
        result = self.cli("reserve_experiment", "--root", self.directory, code=1)
        self.assertIn("保留原目录", result.stderr)
        self.assertEqual((occupied / "reservation.json").read_text(), "original")
        proof, = self.directory.glob(".console-reserve-*/reservation.json")
        self.assertEqual(json.loads(proof.read_text())["number"], "v44")

    def test_reserve_unconfirmed_conflict_with_same_output(self):
        self.drop = "reserve"
        output = self.directory / "reservation.json"
        self.cli("reserve_experiment", "--output", output, code=1)
        self.cli("reserve_experiment", "--output", output, code=1)
        self.assertEqual(len(self.reservations), 1)
        self.assertFalse(output.exists())

    def test_legacy_wait_command_metadata_and_failure(self):
        task = "legacy-submitted"
        receipt = self.directory / "legacy.json"
        command = shlex.join([sys.executable, str(ROOT / "task_events.py"), "--port", self.port,
                              "--session-id", "original legacy", "--wait", "30", "--", task])
        receipt.write_text(json.dumps({"ok": True, "task_id": task, "wait_command": command}))
        self.events.append({"task_id": task, "event_id": 8, "status": "failed"})
        event = self.directory / "terminal.json"
        self.cli("task_events", "--receipt", receipt, "--save", event, "--expect-status", "completed",
                 code=2, default_port=False)
        self.assertEqual(json.loads(event.read_text())["events"][0]["status"], "failed")
        self.cli("task_events", "--receipt", receipt, "--ack-event", event, default_port=False)
        self.assertEqual(self.acks, [{"task_id": task, "cursor": 8}])
        receipt.write_text(json.dumps({"task_id": task, "wait_command": command + " ; touch x"}))
        self.cli("task_events", "--receipt", receipt, code=1, default_port=False)
        self.assertFalse((self.directory / "x").exists())
