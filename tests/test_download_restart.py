"""Completed download checkpoints survive losing their parked process."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4
from task_console import Console
from download_handoff import resume_command


class DownloadRestartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.console = Console(self.root / 'state', str(self.root), '')
        self.console.terminal = lambda *args: None
        self.console.notify = lambda *args: None

    def tearDown(self):
        self.console.lease.close()
        self.temp.cleanup()

    def checkpoint(self, command='finish-only', active=False, maintenance=False):
        task = dict(id=uuid4().hex, run_id=uuid4().hex, name='download',
                    command='download-and-finish', cwd=str(self.root), stderr='',
                    download='', save_hint='', pause_on_failure=False, download_first=True, maintenance=maintenance,
                    status='running' if active else 'waiting', pid=12345)
        run = self.console.run_dir(task)
        run.mkdir(parents=True)
        (run / 'download-ready').write_text('' if command is None else json.dumps(dict(resume_command=command)))
        if active:
            self.console.state['active']['download'] = task
        else:
            self.console.state['queue'].append(task)
        return task

    def restart(self):
        self.console.save()
        self.console.lease.close()
        self.console = Console(self.root / 'state', str(self.root), '')
        self.console.terminal = lambda *args: None
        self.console.notify = lambda *args: None

    def test_marker_validation(self):
        marker = self.root / 'marker'
        for value in ('{}', '{bad', '{"resume_command":" "}'):
            marker.write_text(value)
            with self.assertRaises(ValueError):
                resume_command(marker)
        marker.write_text('')
        self.assertIsNone(resume_command(marker))
        marker.write_text('{"resume_command":" finish "}')
        self.assertEqual(resume_command(marker), 'finish')

    def test_restart_waiting_resumes_without_redownload_or_stale_pid(self):
        before = dict(id='before', command='true')
        self.console.state['queue'].append(before)
        task = self.checkpoint(maintenance=True)
        self.restart()
        self.assertEqual(self.console.state['queue'][0], before)
        resumed = self.console.state['queue'][1]
        self.assertEqual(resumed['id'], task['id'])
        self.assertEqual(resumed['command'], 'finish-only')
        self.assertFalse(resumed['download_first'])
        self.assertNotIn('pid', resumed)
        self.assertNotIn('run_id', resumed)
        self.assertTrue(resumed['maintenance'])
        self.assertIn(task['run_id'], resumed['maintenance_run_ids'])
        self.assertFalse(self.console.state['history'])
        self.assertTrue(self.console.state['paused'])

    def test_recovered_second_stage_keeps_its_schedule(self):
        task = self.checkpoint()
        deadline = time.time() + 60
        task.update(queue_held=True, queue_resume_at=deadline)
        self.restart()
        resumed = self.console.state["queue"][0]
        self.assertTrue(resumed["queue_held"])
        self.assertEqual(resumed["queue_resume_at"], deadline)

    def test_legacy_restart_saved_and_explicit_retry_uses_download_slot(self):
        task = self.checkpoint(None)
        self.restart()
        saved = self.console.state['history'][0]
        self.assertEqual(saved['status'], 'saved')
        self.assertTrue(saved['download_restart_required'])
        self.console.action(dict(action='retry', id=task['id']))
        self.assertFalse(self.console.state['queue'])
        self.assertEqual(self.console.state['downloads'][0]['command'], 'download-and-finish')

    def test_dirty_active_download_checkpoint_recovers_but_main_does_not(self):
        task = self.checkpoint(active=True)
        self.console.state['active']['main'] = dict(id='main', status='running')
        self.restart()
        self.assertEqual(self.console.state['queue'][0]['id'], task['id'])
        self.assertEqual(self.console.state['history'][0]['status'], 'cancelled')
        self.assertFalse(self.console.state['active'])

    def test_graceful_shutdown_preserves_parked_checkpoint(self):
        task = self.checkpoint()
        self.console.parked[task['run_id']] = object()
        self.console.stopping = True
        self.console.finish('download', task, -15, '', None, time.time())
        self.assertFalse(self.console.parked)
        self.assertFalse(self.console.state['history'])
        self.assertEqual(self.console.state['queue'][0]['command'], 'finish-only')
        self.restart()
        self.assertEqual(len(self.console.state['queue']), 1)

    def test_graceful_legacy_shutdown_preserves_saved_record(self):
        task = self.checkpoint(None)
        self.console.parked[task['run_id']] = object()
        self.console.stopping = True
        self.console.finish('download', task, -15, '', None, time.time())
        self.assertEqual(self.console.state['history'][0]['status'], 'saved')

    def test_user_cancel_remains_cancelled(self):
        task = self.checkpoint()
        self.console.parked[task['run_id']] = object()
        task['status'] = 'cancelling'
        self.console.finish('download', task, -15, '', None, time.time())
        self.assertFalse(self.console.state['queue'])
        self.assertEqual(self.console.state['history'][0]['status'], 'cancelled')

    def test_shutdown_after_marker_before_scheduler_discovery(self):
        task = self.checkpoint(active=True)
        self.console.stopping = True
        self.console.finish('download', task, -15, '', None, time.time())
        self.assertFalse(self.console.state['active'])
        self.assertEqual(self.console.state['queue'][0]['command'], 'finish-only')

    def test_real_process_shutdown_then_resume_does_not_repeat_download(self):
        import shlex
        import sys
        hook = Path(__file__).resolve().parents[1] / 'task_console_hook.py'
        resume = "printf resumed >> resumed.txt"
        command = ('# phase: download\nprintf downloaded >> downloaded.txt\n' +
                   shlex.quote(sys.executable) + ' ' + shlex.quote(str(hook)) +
                   ' download-ready --resume-command ' + shlex.quote(resume) + '\n' + resume)
        self.console.state['paused'] = True
        self.console.submit(dict(name='restart-check', command=command, cwd=str(self.root)))
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.console.schedule_once()
            if self.console.parked:
                break
            time.sleep(.02)
        self.assertTrue(self.console.parked)
        self.console.close()
        self.assertFalse(self.console.state['history'])
        self.restart()
        self.console.state['paused'] = False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.console.schedule_once()
            if self.console.state['history']:
                break
            time.sleep(.02)
        self.console.close()  # Wait for finish() persistence before removing the fixture.
        self.assertEqual(self.console.state['history'][0]['status'], 'completed')
        self.assertEqual((self.root / 'downloaded.txt').read_text(), 'downloaded')
        self.assertEqual((self.root / 'resumed.txt').read_text(), 'resumed')

    def test_parked_shutdown_does_not_remove_new_download_slot_owner(self):
        task = self.checkpoint()
        self.console.parked[task['run_id']] = object()
        other = self.checkpoint(active=True)
        process = object()
        self.console.processes['download'] = process
        self.console.stopping = True
        self.console.finish('download', task, -15, '', None, time.time())
        self.assertIs(self.console.state['active']['download'], other)
        self.assertIs(self.console.processes['download'], process)
        self.assertEqual(self.console.state['queue'][0]['id'], task['id'])
