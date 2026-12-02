import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from queue_resume import compute_counts
from task_console import Console


GPU = dict(index=0, used=1024, total=24576, free=23040, usage=0)
IDLE = dict(mode="gpu_idle", gpu=0, duration=15)
MEMORY = dict(mode="gpu_memory", gpu=0, minimum_mib=22000, duration=10)
MISSING = object()


class QueueResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.console = Console(self.root, str(self.root), "")
        self.console.samples.append(dict(at=time.time(), gpu=[GPU]))
        self.console.last_gpu_sample_tick = time.monotonic()

    def tearDown(self):
        self.console.lease.close()
        self.temp.cleanup()

    def pause(self, condition=None):
        self.console.action(dict(action="queue_pause", value=True, condition=condition or {"mode": "manual"}))
        return self.console.state["queue_pause"]

    def update(self, condition, identity=None):
        pause_id, version = identity or self.identity()
        self.console.action(dict(action="set_queue_resume", pause_id=pause_id, version=version, condition=condition))

    def identity(self):
        pause = self.console.state["queue_pause"]
        return pause["id"], pause["version"]

    def sample(self, tick, count=MISSING, resources=GPU, identity=None, lag=0):
        gpu = dict(resources) if resources is not None else None
        if gpu is not None and count is not MISSING:
            gpu["compute_processes"] = count
        with self.console.lock, patch("task_console.time.monotonic", return_value=tick + lag):
            self.console.evaluate_queue_resume(dict(gpu=[gpu] if gpu is not None else [], at=1000 + tick),
                                               tick, identity or self.identity())

    def restart(self):
        self.console.lease.close()
        self.console = Console(self.root, str(self.root), "")

    def test_manual_pause_preserves_running_task_and_download_dispatch(self):
        running = dict(id="existing", status="running", run_id="existing")
        self.console.state["active"]["main"] = running
        self.console.submit(dict(command="# phase: download\ntrue"))
        self.pause()
        with patch("task_console.threading.Thread"):
            self.console.schedule_once()
        self.assertIs(self.console.state["active"]["main"], running)
        self.assertIn("download", self.console.state["active"])
        self.assertEqual(self.console.queue_resume_view()["pause"]["condition"], {"mode": "manual"})

    def test_time_restores_after_restart_at_deadline_but_keeps_per_task_hold(self):
        at = time.time() + 60
        self.pause(dict(mode="time", at=at))
        self.console.action(dict(action="submit", command="true", queue_held=True, queue_resume_at=at+60))
        with patch("task_console.time.time", return_value=at-1):
            self.console.schedule_once()
            self.assertTrue(self.console.state["paused"])
        self.restart()
        with patch("task_console.time.time", return_value=at):
            self.console.schedule_once()
            self.console.schedule_once()
        self.assertFalse(self.console.state["paused"])
        self.assertNotIn("queue_pause", self.console.state)
        self.assertEqual(self.console.state["queue"][0]["queue_resume_at"], at+60)
        self.assertEqual(len(self.console.state["queue_resume_notices"]), 1)

    def test_idle_requires_no_process_and_missing_or_busy_resets_progress(self):
        self.pause(IDLE)
        for tick, count in [(0, 1), (5, 0), (10, 0), (15, 1), (20, 0), (25, MISSING),
                            (30, 0), (35, 0), (40, 0)]:
            self.sample(tick, count)
            self.assertTrue(self.console.state["paused"])
        self.sample(45, 0)
        self.assertFalse(self.console.state["paused"])
        notice = self.console.state["queue_resume_notices"][0]
        self.assertEqual(notice["snapshot"]["compute_processes"], 0)
        self.assertEqual(notice["condition"], IDLE)

    def test_memory_uses_shared_sampling_and_does_not_pause_after_trigger(self):
        self.pause(MEMORY)
        identity = self.identity()
        self.sample(0, 3)
        self.sample(5, 3, resources={**GPU, "free": 20000})
        self.sample(10, 3)
        self.sample(15, 3)
        self.sample(20, 3, lag=6)
        self.assertTrue(self.console.state["paused"])
        self.sample(25, 3)
        self.sample(40, 3)
        self.assertTrue(self.console.state["paused"])
        self.sample(45, 3)
        self.sample(50, 3)
        self.assertFalse(self.console.state["paused"])
        self.sample(55, 3, resources=None, identity=identity)
        self.assertFalse(self.console.state["paused"])
        self.assertEqual(len(self.console.state["queue_resume_notices"]), 1)

    def test_resume_view_uses_current_performance_sample(self):
        self.pause(IDLE)
        identity = self.identity()
        sample = dict(at=1000, gpu=[{**GPU, "compute_processes": 2}])
        with self.console.lock, patch("task_console.time.monotonic", return_value=5):
            self.console.samples.append(sample)
            self.console.last_gpu_sample_tick = 5
            self.console.evaluate_queue_resume(sample, 5, identity)
            progress = self.console.queue_resume_view()["progress"]
            self.assertEqual(progress["compute_processes"], 2)
            self.assertEqual(progress["free_mib"], GPU["free"])
            self.assertNotIn("free_mib", self.console.queue_resume_progress)
            self.assertNotIn("compute_processes", self.console.queue_resume_progress)
            self.console.samples.append(dict(at=1001, gpu=[]))
            self.console.last_gpu_sample_tick = 6
            self.assertFalse(self.console.queue_resume_view()["sample_available"])

    def test_zero_duration_uses_first_valid_sample(self):
        self.pause({**IDLE, "duration": 0})
        self.sample(0)
        self.assertTrue(self.console.state["paused"])
        self.sample(5, 0)
        self.assertFalse(self.console.state["paused"])

    def test_new_pause_and_replacement_ignore_old_configuration(self):
        self.pause(IDLE)
        original = self.identity()
        self.sample(0, 0)
        self.sample(5, 0)
        self.update({**IDLE, "duration": 5})
        self.sample(10, 0, identity=original)
        self.assertTrue(self.console.state["paused"])
        with self.assertRaises(ValueError):
            self.update(MEMORY, original)
        self.sample(15, 0)
        updated = self.identity()
        self.console.action(dict(action="queue_pause", value=False))
        with self.assertRaises(ValueError):
            self.update(MEMORY, updated)
        self.pause()
        self.sample(25, 0, identity=updated)
        self.assertTrue(self.console.state["paused"])
        self.assertFalse(self.console.state.get("queue_resume_notices"))

    def test_failed_running_task_replaces_an_existing_automatic_condition(self):
        ident = self.console.submit(dict(command="false", pause_on_failure=True, name="失败样本"))
        with patch("task_console.threading.Thread"):
            self.console.schedule_once()
        task = self.console.state["active"]["main"]
        self.assertEqual(task["id"], ident)
        self.pause(IDLE)
        old = self.identity()
        with patch.object(self.console, "notify"), patch.object(self.console, "terminal"):
            self.console.finish("main", task, 1, "", None, time.time())
        self.assertNotEqual(self.identity(), old)
        view = self.console.queue_resume_view()
        self.assertIn("失败样本", view["pause"]["reason"])
        self.assertEqual(view["pause"]["condition"], {"mode":"manual"})

    def test_restart_gpu_starts_new_streak_and_invalid_legacy_state_stays_paused(self):
        self.pause(IDLE)
        self.sample(0, 0)
        self.sample(10, 0)
        self.restart()
        self.sample(15, 0)
        self.assertTrue(self.console.state["paused"])
        self.assertEqual(self.console.queue_resume_progress["elapsed"], 0)
        for legacy in ({"paused": True}, {"paused": True, "queue_pause": {"condition": "broken"}}):
            self.console.state_file.write_text(json.dumps(legacy))
            self.restart()
            self.assertEqual(self.console.state["queue_pause"]["condition"], {"mode": "manual"})

    def test_notification_failure_is_not_retried_or_rolled_back(self):
        self.pause({**MEMORY, "duration": 0})
        self.sample(0)
        attempted = threading.Event()

        def fail(*args):
            attempted.set()
            return False

        with patch.object(self.console, "push_notification", side_effect=fail) as push, \
             patch.object(self.console, "fallback_email", return_value=False):
            worker = threading.Thread(target=self.console.deliver_queue_resume_notices)
            worker.start()
            try:
                self.assertTrue(attempted.wait(3))
            finally:
                with self.console.event_changed:
                    self.console.stopping = True
                    self.console.event_changed.notify_all()
                worker.join(3)
            push.assert_called_once()
        self.assertFalse(self.console.state["paused"])
        self.assertFalse(self.console.state["queue_resume_notices"])
        self.assertFalse(self.console.state["history"])

    def test_process_samples_require_gpu_uuid_and_valid_pids(self):
        ids = {"GPU-abc", "GPU-def"}
        self.assertEqual(compute_counts("", ids), {"GPU-abc": 0, "GPU-def": 0})
        self.assertEqual(compute_counts("GPU-abc, 20\nGPU-abc, 20\nGPU-def, 25", ids),
                         {"GPU-abc": 1, "GPU-def": 1})
        for invalid in ("Not Supported", "GPU-abc, N/A", "GPU-unknown, 20"):
            with self.assertRaises(ValueError):
                compute_counts(invalid, ids)

    def test_past_time_and_invalid_memory_are_rejected(self):
        for condition in (dict(mode="time", at=time.time()-1), {**MEMORY, "minimum_mib": 24577},
                          {**IDLE, "gpu": 10}, {**IDLE, "duration": -1}):
            with self.assertRaises(ValueError):
                self.pause(condition)
        self.assertFalse(self.console.state["paused"])
