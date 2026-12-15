import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from tests.test_vehicle_clearance import clearance_map
from ward_patrol_web.workspace import Workspace
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime


class FollowUpTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(tmp.name)
        doc, self.models, cars = clearance_map()
        self.cars = cars[:1]
        self.doc = self.ws.save_map(doc)
        self.map_id = doc['id']
        self.core = self.runtime()

    def runtime(self):
        core = ZhongyiRuntime(self.doc,self.models,self.cars,self.ws.root/'runs')
        self.addCleanup(core.close)
        return core

    def start(self, core):
        core.submit(dict(action='resume'))
        core.advance()
        self.ws.submit_queued_editor_tasks(core.snapshot(), core.submit)
        core.advance()

    def test_report_gate_and_recheck(self):
        manager = self.ws.incidents
        case = {}
        def change(action):
            case.update(manager.change(dict(map_id=self.map_id,version=self.doc['version'],actor='验收',
                bed='201-service',note='检查',id=case.get('id'),revision=case.get('revision'),action=action),self.core))
        change('report')
        with self.assertRaises(ValueError):
            change('archive')
        for action in ('accept','resolve','dispatch'):
            change(action)
        with self.assertRaises(ValueError):
            change('pass')
        self.start(self.core)
        for _ in range(1000):
            self.core.advance()
        change('pass')
        change('archive')
        self.assertEqual(manager.list(self.map_id,self.core),[])
        self.assertEqual(len(manager.list('',self.core,True)[0]['history']),6)

    def test_auto_alert_once(self):
        frame = self.core.snapshot()
        frame['tasks'] = [dict(task_id='1',bed_id='201-service',status='assigned',robot_id='R1')]
        frame['robots'][0].update(task_id='1',status='waiting_elevator')
        for elapsed in (0,59,60,61):
            frame['elapsed'] = elapsed
            self.ws.incidents.observe(frame)
        self.assertEqual(len(self.ws.incidents.list(self.map_id,self.core)),1)

    def test_lost_last_frame_and_ack(self):
        self.ws.save_editor_task(dict(request_id='a'*32,map_id=self.map_id,task=dict(service='dwell'),
            count=1,period=0,beds=['201-service','202-service']),self.core)
        self.start(self.core)
        for _ in range(1400):
            self.core.advance()
            if self.core.snapshot()['tasks'][0]['status']=='completed':
                break
        # Crash after SQLite commit, before frame and acknowledgement are flushed.
        (self.core.directory/'snapshots.jsonl').write_bytes(b'{"partial"')
        (self.core.directory/'events.jsonl').write_bytes(b'')
        runner = Mock()
        runner.snapshot.return_value = {}
        recovered = Workspace(self.ws.root).editor_tasks(self.map_id,runner)[0]
        self.assertEqual(recovered['retained_visit_states'],{'0':'completed'})
        new = self.runtime()
        self.start(new)
        self.assertEqual([t['bed_id'] for t in new.snapshot()['tasks']],['202-service'])
        self.assertEqual(new.snapshot()['task_specs']['1']['visit_index'],1)

    def test_replay_pages_and_torn_write(self):
        path = self.core.directory/'snapshots.jsonl'
        path.write_bytes(b''.join(json.dumps(dict(step=i)).encode()+b'\n' for i in range(77))+b'{"step":')
        page = self.ws.read_run(self.core.run_id,64)
        self.assertEqual((page['total'],len(page['snapshots'])),(77,13))
        with path.open('ab') as stream:
            stream.write(b'77}\n')
        self.assertEqual(self.ws.read_run(self.core.run_id,77)['snapshots'],[{'step':77}])
        with self.assertRaises(ValueError):
            self.ws.read_run(self.core.run_id,-1)
