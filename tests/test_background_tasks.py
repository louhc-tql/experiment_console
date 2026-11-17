"""CPU-only scheduler/protocol tests; no notification services or GPUs."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from background_policy import next_main_index, validate_background
from task_console import Console


class RunningProcess:
    def poll(self):
        return None


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.console = Console(self.root / 'state', self.root, '')
        self.console.notify = lambda task: None
        self.console.terminal = lambda *args: None

    def tearDown(self):
        self.console.lease.close()
        self.temporary.cleanup()

    def submit(self, name, background=False):
        return self.console.action(dict(action='submit', name=name, cwd=str(self.root),
                                        command='true', background=background))

    def running(self, capable=True):
        self.submit('service', True)
        task = self.console.state['queue'].pop()
        task.update(run_id='original', status='running', started=time.time())
        run = self.console.run_dir(task)
        run.mkdir(parents=True)
        if capable:
            (run / 'save-capability').write_text('Checkpoint and release')
        self.console.state['active']['main'] = task
        self.console.processes['main'] = RunningProcess()
        return task

    def finish(self, task, resume='exec resume-service', code=0):
        self.console.finish('main', task, code, '' if resume else 'checkpoint failed', resume, time.time())

    def test_normal_fifo_precedes_background_without_reordering_normal_work(self):
        self.submit('idle', True)
        self.submit('first')
        self.submit('second')
        queue = self.console.state['queue']
        self.assertEqual(queue[next_main_index(queue)]['name'], 'first')
        with patch('task_console.threading.Thread'):
            self.console.schedule_once()
        self.assertEqual(self.console.state['active']['main']['name'], 'first')
        self.assertEqual([t['name'] for t in self.console.state['queue']], ['idle', 'second'])

    def test_preemption_saves_once_then_resumes_same_task_after_ordinary_work(self):
        task = self.running()
        self.submit('experiment')
        self.console.schedule_once()
        self.assertEqual(task['save_reason'], 'preempt')
        marker = self.console.run_dir(task) / 'save.request'
        stamp = marker.stat().st_mtime_ns
        self.submit('another')
        self.console.schedule_once()
        self.assertEqual(marker.stat().st_mtime_ns, stamp)
        self.finish(task)
        queued = self.console.state['queue']
        resumed = next(t for t in queued if t.get('background'))
        self.assertEqual(resumed['id'], task['id'])
        self.assertEqual(resumed['command'], 'exec resume-service')
        self.assertEqual(resumed['yield_count'], 1)
        self.assertNotIn('save_reason', resumed)
        self.assertNotIn('run_id', resumed)
        self.assertTrue((self.console.run_dir(task) / 'task-result.json').exists())
        self.assertFalse(self.console.state['history'])
        with patch('task_console.threading.Thread'):
            self.console.schedule_once()
        self.assertEqual(self.console.state['active']['main']['name'], 'experiment')

    def test_manual_save_during_drain_suppresses_automatic_resume(self):
        task = self.running()
        self.submit('experiment')
        self.console.schedule_once()
        self.console.action(dict(action='save', id=task['id']))
        self.finish(task)
        self.assertEqual(task['save_reason'], 'manual')
        self.assertFalse(any(t.get('background') for t in self.console.state['queue']))
        self.assertEqual(self.console.state['history'][0]['status'], 'saved')

    def test_manual_save_without_preemption_stays_stopped(self):
        task = self.running()
        self.console.discover_script_state()
        self.console.action(dict(action='save', id=task['id']))
        self.finish(task)
        self.assertFalse(self.console.state['queue'])

    def test_failed_save_does_not_retry_or_loop(self):
        task = self.running()
        self.submit('experiment')
        self.console.schedule_once()
        self.finish(task, resume=None, code=1)
        self.assertEqual(self.console.state['history'][0]['status'], 'failed')
        self.assertEqual(len(self.console.state['queue']), 1)

    def test_missing_capability_and_paused_queue_do_not_preempt(self):
        task = self.running(capable=False)
        self.submit('experiment')
        self.console.schedule_once()
        self.assertEqual(task['status'], 'running')
        (self.console.run_dir(task) / 'save-capability').write_text('Can save')
        self.console.state['paused'] = True
        self.console.schedule_once()
        self.assertEqual(task['status'], 'running')

    def test_download_alone_does_not_preempt(self):
        task = self.running()
        self.console.discover_script_state()
        from background_policy import should_yield
        self.console.state['downloads'].append({'background': False})
        self.assertFalse(should_yield(task, self.console.state['queue']))

    def test_waiting_background_can_be_stopped_and_explicitly_retried(self):
        id = self.submit('idle', True)
        self.console.action(dict(action='stop_background', id=id))
        self.assertFalse(self.console.state['queue'])
        self.assertEqual(self.console.state['history'][0]['status'], 'saved')
        self.console.action(dict(action='retry', id=id))
        self.assertEqual(self.console.state['queue'][0]['id'], id)
        self.assertTrue(self.console.state['queue'][0]['background'])

    def test_old_saved_task_can_opt_into_background_on_retry(self):
        task = self.running()
        self.console.discover_script_state()
        self.console.action(dict(action='save', id=task['id']))
        self.finish(task)
        self.console.state['history'][0].pop('background')
        self.console.action(dict(action='retry', id=task['id'], background=True))
        self.assertTrue(self.console.state['queue'][0]['background'])

    def test_flag_validation_and_live_adoption(self):
        for value in ['true', 1, None]:
            with self.assertRaises(ValueError):
                validate_background(value)
        with self.assertRaises(ValueError):
            validate_background(True, download_first=True)
        task = self.submit('ordinary')
        self.console.action(dict(action='set_background', id=task, value=True))
        self.assertTrue(self.console.state['queue'][0]['background'])
        with self.assertRaises(ValueError):
            self.console.action(dict(action='submit', command='# phase: download\ntrue', background=True))

    def test_real_checkpoint_process_yields_and_resumes_without_overlap(self):
        import shlex
        import sys
        script = self.root / 'background.py'
        command = shlex.join([sys.executable, str(script)])
        script.write_text("""import json,os,time
from pathlib import Path
cap=Path(os.environ['TASK_CONSOLE_SAVE_CAPABILITY'])
cap.write_text('Finish current unit and checkpoint')
request=Path(os.environ['TASK_CONSOLE_SAVE_REQUEST'])
while not request.exists():time.sleep(.01)
time.sleep(.1)
Path(os.environ['TASK_CONSOLE_SAVE_RESULT']).write_text(json.dumps(dict(ok=True,resume_command=COMMAND)))
""".replace('COMMAND', repr(command)))
        id = self.console.action(dict(action='submit', name='idle process', command=command,
                                      cwd=str(self.root), background=True))

        def until(predicate):
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                self.console.schedule_once()
                if predicate():
                    return
                time.sleep(.02)
            self.fail('Timed out waiting for scheduler transition')

        try:
            until(lambda: bool(self.console.state['active'].get('main', {}).get('save_hint')))
            marker = self.root / 'ordinary-finished'
            self.console.action(dict(action='submit', name='ordinary', cwd=str(self.root),
                                     command='touch ' + shlex.quote(str(marker))))
            until(lambda: marker.exists() and self.console.state['active'].get('main', {}).get('id') == id
                  and self.console.state['active']['main'].get('yield_count') == 1
                  and self.console.state['active']['main'].get('save_hint'))
            self.console.action(dict(action='save', id=id))
            until(lambda: not self.console.state['active'])
            self.assertFalse(self.console.state['queue'])
            saved = [t for t in self.console.state['history'] if t['id'] == id]
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]['status'], 'saved')
            self.assertEqual(saved[0]['yield_count'], 1)
            self.assertEqual(len(list((self.root / 'state/runs').glob('*/task-result.json'))), 1)
        finally:
            self.console.close()

    def test_restart_keeps_queued_policy_but_does_not_auto_revive_active_task(self):
        self.submit('idle', True)
        self.console.save()
        self.console.lease.close()
        restored = Console(self.root / 'state', self.root, '')
        try:
            self.assertTrue(restored.state['queue'][0]['background'])
        finally:
            restored.lease.close()
        self.console.lease = (self.root / 'unused').open('a')


if __name__ == '__main__':
    unittest.main()
