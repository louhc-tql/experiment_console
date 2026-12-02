"""Pending ordering, persistence and slot/class isolation without live tasks."""
import copy
import json
import threading
import urllib.request
import urllib.error
from http.server import ThreadingHTTPServer
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from queue_order import move_pending
from task_console import Console, handler_for


class QueueOrderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.console = Console(self.root/'state', str(self.root), '')
        self.console.notify = lambda task: None
        self.console.terminal = lambda *args: None
    def tearDown(self):
        self.console.lease.close()
        self.temp.cleanup()
    def submit(self, name, background=False, download=False):
        return self.console.action(dict(action='submit', name=name, cwd=str(self.root),
            command=('# phase: download\n' if download else '')+'true', background=background))
    def move(self, id, direction):
        self.console.action(dict(action='queue_move', id=id, direction=direction))
    def names(self, key='queue'):
        return [t['name'] for t in self.console.state[key]]
    def test_holds_skip_main_tasks_but_do_not_block_the_download_stage(self):
        held = self.submit("held")
        self.console.action(dict(action="set_queue_hold", id=held, queue_held=True))
        ready = self.submit("ready")
        download = self.submit("download", download=True)
        self.console.action(dict(action="set_queue_hold", id=download, queue_held=True))
        self.submit("later-download", download=True)
        with patch("task_console.threading.Thread"):
            self.console.schedule_once()
        self.assertEqual(self.console.state["active"]["main"]["id"], ready)
        self.assertEqual(self.console.state["active"]["download"]["id"], download)
        self.assertEqual(self.console.state["queue"][0]["id"], held)
        self.assertTrue(self.console.state["active"]["download"]["queue_held"])

    def test_active_download_can_update_second_stage_hold(self):
        ident = self.submit("download", download=True)
        with patch("task_console.threading.Thread"):
            self.console.schedule_once()
        live = self.console.state["active"]["download"]
        deadline = time.time() + 300
        self.console.action(dict(action="set_queue_hold", id=ident, queue_held=True, queue_resume_at=deadline))
        self.assertEqual(live["status"], "starting")
        self.assertTrue(live["queue_held"])
        self.assertEqual(live["queue_resume_at"], deadline)
        self.console.action(dict(action="set_queue_hold", id=ident, queue_held=False))
        self.assertNotIn("queue_resume_at", live)

    def test_performance_ranges_include_running_and_clip_by_retention(self):
        from task_console import HISTORY_SECONDS

        now = time.time()
        active = dict(run_id="active", started=now-HISTORY_SECONDS-1, status="running")
        completed = dict(id="done", run_id="finished", started=now-20, ended=now-10, status="completed")
        self.console.state["active"]["main"] = active
        self.console.state["history"].append(completed)
        self.console.state["task_events"] = [dict(completed, task_id="done")]
        self.assertEqual(self.console.performance_ranges(now), [
            dict(start=active["started"], end=now, kind="running"),
            dict(start=completed["started"], end=completed["ended"], kind="completed"),
        ])

    def test_scheduled_release_survives_restart_and_respects_global_pause(self):
        self.console.action(dict(action="queue_pause", value=True))
        resume_at = time.time() + 600
        held = self.console.action(dict(
            action="submit", command="true", queue_held=True, queue_resume_at=resume_at))
        self.console.lease.close()
        self.console = Console(self.root/'state', str(self.root), '')
        self.console.schedule_once()
        task = self.console.state["queue"][0]
        self.assertTrue(task["queue_held"])
        with patch("task_console.time.time", return_value=resume_at), patch("task_console.threading.Thread"):
            self.console.schedule_once()
            self.assertNotIn("queue_held", task)
            self.assertFalse(self.console.state["active"])
            self.console.action(dict(action="queue_pause", value=False))
            self.console.schedule_once()
            self.assertEqual(self.console.state["active"]["main"]["id"], held)

    def test_manual_release_clears_timer_and_held_work_does_not_preempt_background(self):
        from background_policy import should_yield
        held = self.console.submit(dict(command="true", queue_held=True, queue_resume_at=time.time()+60))
        queue = self.console.state["queue"]
        background = dict(background=True, status="running", save_hint="checkpoint")
        self.assertFalse(should_yield(background, queue))
        self.console.action(dict(action="set_queue_hold", id=held, queue_held=False))
        self.assertNotIn("queue_resume_at", queue[0])
        self.assertTrue(should_yield(background, queue))

    def test_cancel_pending_moves_all_queue_classes_to_history(self):
        ids = [self.submit("main"), self.submit("idle", background=True),
               self.submit("download", download=True)]
        for task_id in ids:
            self.console.action(dict(action="queue_cancel", id=task_id))
        self.assertFalse(self.console.state["queue"])
        self.assertFalse(self.console.state["downloads"])
        state = json.loads(self.console.state_file.read_text())
        self.assertEqual([t["id"] for t in state["history"]], ids[::-1])
        self.assertTrue(all(t["status"]=="cancelled" and t["exit_code"] is None
                            for t in state["history"]))

    def test_cancel_parked_does_not_touch_other_active_download(self):
        task_id = self.submit("parked", download=True)
        task = self.console.state["downloads"].pop()
        task.update(status="waiting", started=time.time(), run_id="a"*32)
        self.console.state["queue"].append(task)
        parked = object()
        self.console.parked[task["run_id"]] = parked
        other = {"id": "other"}
        self.console.state["active"]["download"] = other
        with patch.object(self.console, "stop_group") as stop:
            self.console.action(dict(action="queue_cancel", id=task_id))
            stop.assert_called_once_with(parked)
        self.assertFalse(self.console.state["queue"])
        self.console.finish("download", task, -15, "", None, time.time())
        self.assertEqual(self.console.state["history"][0]["status"], "cancelled")
        self.assertIs(self.console.state["active"]["download"], other)

    def test_all_directions_and_boundary_noop(self):
        a,b,c=[self.submit(x) for x in ('a','b','c')]
        self.move(c,'first');self.assertEqual(self.names(),['c','a','b'])
        self.move(c,'down');self.assertEqual(self.names(),['a','c','b'])
        self.move(b,'up');self.assertEqual(self.names(),['a','b','c'])
        self.move(a,'last');self.assertEqual(self.names(),['b','c','a'])
        self.move(b,'up');self.move(a,'down');self.assertEqual(self.names(),['b','c','a'])
    def test_classes_keep_relative_priority_and_other_class_slots(self):
        idle1=self.submit('idle1',True);a=self.submit('a');idle2=self.submit('idle2',True);b=self.submit('b')
        self.move(b,'first');self.assertEqual(self.names(),['idle1','b','idle2','a'])
        self.move(idle2,'first');self.assertEqual(self.names(),['idle2','b','idle1','a'])
        with patch('task_console.threading.Thread'):self.console.schedule_once()
        self.assertEqual(self.console.state['active']['main']['id'],b)
    def test_download_move_does_not_touch_main(self):
        self.submit('main');a=self.submit('download1',download=True);b=self.submit('download2',download=True)
        self.move(b,'first');self.assertEqual(self.names('downloads'),['download2','download1']);self.assertEqual(self.names(),['main'])
    def test_parked_handoff_retains_task_and_process_identity(self):
        a=self.submit('handoff');self.submit('later');task=self.console.state['queue'][0]
        task.update(status='waiting',run_id='parked-run');process=object();self.console.parked['parked-run']=process
        self.move(a,'last');self.assertIs(self.console.state['queue'][-1],task);self.assertIs(self.console.parked['parked-run'],process)
        self.assertEqual(task['status'],'waiting')
    def test_active_task_and_stale_ids_rejected_without_changes(self):
        a=self.submit('running');task=self.console.state['queue'].pop();self.console.state['active']['main']=task
        self.submit('pending');original=copy.deepcopy(self.console.state)
        for id in (a,'missing'):
            with self.assertRaises(ValueError):self.move(id,'first')
            self.assertEqual(self.console.state,original)
    def test_invalid_requests_atomic_and_persistence(self):
        a=self.submit('a');b=self.submit('b');original=copy.deepcopy(self.console.state)
        for direction in ('sideways',None,[],1):
            with self.assertRaises(ValueError):self.move(a,direction)
            self.assertEqual(self.console.state,original)
        self.move(b,'first');self.console.lease.close()
        self.console=Console(self.root/'state',str(self.root),'');self.assertEqual(self.names(),['b','a'])
    def test_http_capability_auth_and_move(self):
        a=self.submit('a');b=self.submit('b')
        server=ThreadingHTTPServer(('127.0.0.1',0),lambda *args:None)
        port=server.server_address[1];server.RequestHandlerClass=handler_for(self.console,port)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base=f'http://127.0.0.1:{port}'
        try:
            with urllib.request.urlopen(base+'/api/state') as response:state=json.load(response)
            self.assertTrue(state['queue_reorder_supported'])
            payload=json.dumps(dict(action='queue_move',id=b,direction='first')).encode()
            request=urllib.request.Request(base+'/api/action',data=payload,headers={'Content-Type':'application/json','X-Console-Token':'wrong'})
            with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(request)
            self.assertEqual(error.exception.code,403);self.assertEqual(self.names(),['a','b'])
            request=urllib.request.Request(base+'/api/action',data=payload,headers={'Content-Type':'application/json','X-Console-Token':state['token']})
            with urllib.request.urlopen(request) as response:self.assertTrue(json.load(response)['ok'])
            self.assertEqual(self.names(),['b','a'])
        finally:
            server.shutdown();server.server_close();thread.join(timeout=2)

    def test_single_task_is_safe(self):
        a=self.submit('a')
        for direction in ('first','last','up','down'):self.move(a,direction)
        self.assertEqual(self.names(),['a'])

if __name__=='__main__':unittest.main()
