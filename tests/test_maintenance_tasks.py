"""Explicit maintenance retention, continuation ownership and cleanup failures."""
import json
import io
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
from task_console import Console
from maintenance_policy import remember_run

class RunningProcess:
    def poll(self):return None

class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.console=Console(self.root/'state',str(self.root),'');self.notices=[]
        self.console.notify=lambda task:self.notices.append(task['status'])
        self.console.terminal=lambda *args:None
    def tearDown(self):self.console.lease.close();self.temp.cleanup()
    def submit(self,maintenance=True,background=False):
        return self.console.action(dict(action='submit',name='maintenance-check',cwd=str(self.root),command='true',maintenance=maintenance,background=background))
    def start(self,id=None,slot='main'):
        if id is None:id=self.submit()
        queue=self.console.state['queue'];task=next(t for t in queue if t['id']==id);queue.remove(task)
        task.update(run_id=uuid4().hex,status='running',started=time.time());remember_run(task)
        self.console.state['active'][slot]=task;self.console.processes[slot]=RunningProcess()
        run=self.console.run_dir(task);run.mkdir(parents=True)
        for name in ('stdout','stderr','stderr.web','performance.jsonl','save.request'):(run/name).write_text('diagnostic')
        return task,run
    def finish(self,task,code=0,resume=None,slot='main'):
        self.console.finish(slot,task,code,'',resume,time.time())
    def test_success_removes_history_state_and_owned_artifacts_only(self):
        task,run=self.start();other=self.root/'state/runs'/uuid4().hex;other.mkdir();(other/'keep').write_text('keep')
        external=self.root/'external-stderr.log';external.write_text('external');task['stderr']=str(external)
        self.finish(task)
        self.assertFalse(run.exists());self.assertTrue((other/'keep').exists());self.assertTrue(external.exists())
        self.assertFalse(self.console.state['history']);self.assertFalse(self.console.state['active']);self.assertFalse(self.notices)
        self.assertNotIn(task['id'],self.console.state_file.read_text())
    def test_success_reports_performance_events_until_they_expire(self):
        from task_console import HISTORY_SECONDS

        task, _ = self.start()
        self.finish(task)
        self.assertEqual(self.console.performance_events(task['ended']), [
            {'at': task['started'], 'kind': 'started', 'name': task['name'], 'run': task['run_id']},
            {'at': task['ended'], 'kind': 'completed', 'name': task['name'], 'run': task['run_id']},
        ])
        self.assertEqual(self.console.performance_events(task['ended'] + HISTORY_SECONDS + 1), [])
        self.assertFalse(self.console.maintenance_transitions)

    def test_ordinary_success_is_unchanged(self):
        task,run=self.start(self.submit(False));self.finish(task)
        self.assertTrue(run.exists());self.assertEqual(self.console.state['history'][0]['status'],'completed');self.assertEqual(self.notices,['completed'])
    def test_failure_and_cancel_keep_records(self):
        for cancelling,code in [(False,1),(True,-15)]:
            task,run=self.start()
            if cancelling:task['status']='cancelling'
            self.finish(task,code)
            self.assertTrue(run.exists());self.assertEqual(self.console.state['history'][0]['status'],'cancelled' if cancelling else 'failed')
    def test_saved_continuation_cleans_all_its_runs_after_success(self):
        task,first=self.start();self.finish(task,resume='true')
        self.assertTrue(first.exists());self.assertEqual(self.console.state['history'][0]['status'],'saved')
        self.console.action(dict(action='retry',id=task['id']));next_task,last=self.start(task['id'])
        self.assertTrue(next_task['maintenance']);self.assertIn(first.name,next_task['maintenance_run_ids'])
        self.finish(next_task);self.assertFalse(first.exists());self.assertFalse(last.exists());self.assertFalse(self.console.state['history'])
    def test_failed_retry_does_not_delete_original_error(self):
        task,failed=self.start();self.finish(task,code=1)
        self.console.action(dict(action='retry',id=task['id']));retry=self.console.state['queue'][0]
        self.assertNotEqual(retry['id'],task['id']);next_task,last=self.start(retry['id']);self.finish(next_task)
        self.assertTrue(failed.exists());self.assertFalse(last.exists());self.assertEqual(len(self.console.state['history']),1)
        self.assertEqual(self.console.state['history'][0]['id'],task['id'])
    def test_background_yield_and_eventual_success(self):
        task,first=self.start(self.submit(background=True));task['save_reason']='preempt';self.finish(task,resume='true')
        resumed=self.console.state['queue'][0];self.assertTrue(resumed['maintenance']);self.assertTrue((first/'task-result.json').exists())
        next_task,last=self.start(resumed['id']);self.finish(next_task)
        self.assertFalse(first.exists());self.assertFalse(last.exists());self.assertFalse(self.console.state['history'])
    def test_legacy_download_handoff_retains_flag_and_run_list(self):
        task,first=self.start(slot='download');self.finish(task,slot='download')
        queued=self.console.state['queue'][0];self.assertTrue(queued['maintenance']);self.assertIn(first.name,queued['maintenance_run_ids'])
        next_task,last=self.start(queued['id']);self.finish(next_task)
        self.assertFalse(first.exists());self.assertFalse(last.exists())
    def test_cleanup_failure_is_an_error_not_hidden_success(self):
        task,run=self.start()
        with patch('task_console.purge_runs',side_effect=OSError('disk denied')):self.finish(task)
        self.assertTrue(run.exists());r=self.console.state['history'][0];self.assertEqual(r['status'],'failed');self.assertIn('disk denied',r['detail']);self.assertEqual(self.notices,['failed'])
    def test_symlink_is_not_followed(self):
        task,run=self.start();import shutil;shutil.rmtree(run)
        external=self.root/'outside';external.mkdir();(external/'keep').write_text('keep');run.symlink_to(external,target_is_directory=True)
        self.finish(task);self.assertFalse(run.is_symlink());self.assertTrue((external/'keep').exists())
    def test_invalid_run_path_prevents_deletion(self):
        task,run=self.start();task['maintenance_run_ids'].append('../outside')
        self.finish(task);self.assertTrue(run.exists());self.assertEqual(self.console.state['history'][0]['status'],'failed')
    def test_live_marking_and_strict_boolean_validation(self):
        task,run=self.start(self.submit(False));self.console.action(dict(action='set_maintenance',id=task['id'],value=True))
        self.assertIn(run.name,task['maintenance_run_ids'])
        for value in ('true',1,None):
            with self.assertRaises(ValueError):self.console.action(dict(action='set_maintenance',id=task['id'],value=value))
        self.finish(task);self.assertFalse(run.exists())
    def test_saved_restart_keeps_retention_chain(self):
        task,first=self.start();self.finish(task,resume='true');self.console.lease.close()
        self.console=Console(self.root/'state',str(self.root),'');self.console.notify=lambda _:None;self.console.terminal=lambda *args:None
        self.console.action(dict(action='retry',id=task['id']));resumed,last=self.start(task['id']);self.finish(resumed)
        self.assertFalse(first.exists());self.assertFalse(last.exists())
    def test_cli_checks_capability_before_submission(self):
        import enqueue_experiment as cli
        response=io.StringIO(json.dumps({'token':'test','maintenance_supported':False}))
        with patch.object(sys,'argv',['enqueue','--maintenance']),patch.object(sys,'stdin',io.StringIO('true')),patch.object(sys,'stdout',io.StringIO()),patch.object(cli,'urlopen',return_value=response) as opened:
            self.assertEqual(cli.main(),1);self.assertEqual(opened.call_count,1)
    def test_cli_submits_explicit_maintenance_flag(self):
        import enqueue_experiment as cli
        posted=[]
        def opener(request,timeout):
            if isinstance(request,str):return io.StringIO(json.dumps({'token':'test','maintenance_supported':True}))
            posted.append(json.loads(request.data));return io.StringIO(json.dumps({'ok':True,'task_id':'fixture'}))
        with patch.object(sys,'argv',['enqueue','--maintenance']),patch.object(sys,'stdin',io.StringIO('true')),patch.object(sys,'stdout',io.StringIO()),patch.object(cli,'urlopen',side_effect=opener):self.assertEqual(cli.main(),0)
        self.assertTrue(posted[0]['maintenance']);self.assertFalse(posted[0]['pause_on_failure'])

    def test_real_process_success_output_files_are_closed_and_removed(self):
        self.console.action(dict(action='submit',name='maintenance-process',cwd=str(self.root),command='printf maintenance-process-check',maintenance=True))
        self.console.schedule_once();deadline=time.monotonic()+5
        while self.console.state['active'] and time.monotonic()<deadline:time.sleep(.02)
        self.console.close()  # Synchronize with the worker's final state save.
        self.assertFalse(self.console.state['active']);self.assertFalse(self.console.state['history'])
        self.assertFalse(list((self.root/'state/runs').iterdir()))

if __name__=='__main__':unittest.main()
