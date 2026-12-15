from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from tests.test_vehicle_clearance import clearance_map
from ward_patrol_web.workspace import Workspace
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime
from ward_patrol_web.census import service_beds


class IntegratedPatrol(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Workspace(tmp.name)
        doc, self.models, cars = clearance_map()
        self.doc = self.ws.save_map(doc)
        self.core = ZhongyiRuntime(self.doc, self.models, cars[:1], self.ws.root/'runs', self.ws.census)
        self.addCleanup(self.core.close)
        self.key = service_beds(self.doc)['201-service']
        self.record = dict(request_id=uuid4().hex, map_id=doc['id'], version=self.doc['version'],
                           task=dict(service='dwell'), count=1, period=0, beds=['201-service'])

    def register(self):
        registration = self.ws.census.change(self.doc, dict(action='register', key=self.key,
            patient=dict(name='模拟', age_months=384, sex='male')))
        return self.ws.census.change(self.doc, dict(action='check_in', key=self.key,
            revision=registration['patient']['revision']))['patient']['revision']

    def dispatch(self):
        self.core.submit(dict(action='resume'))
        self.core.advance()
        self.ws.submit_queued_editor_tasks(self.core.snapshot(), self.core.submit)
        self.core.advance()

    def finish(self):
        for _ in range(1600):
            self.core.advance()
            if self.core.snapshot()['tasks'][-1]['status']=='completed':
                return
        self.fail('未完成巡检')

    def test_cross_floor_sample_and_rerun(self):
        with self.assertRaisesRegex(ValueError,'空床'):
            self.ws.save_editor_task(self.record, self.core)
        revision = self.register()
        task = self.ws.save_editor_task(self.record, self.core)
        self.dispatch()
        self.finish()
        self.assertIn('elevator_departed',[event['event'] for event in self.core.events])
        history = Workspace(self.ws.root).census.history(self.key, revision)
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]['patrol_id'],task['id'])
        self.assertTrue(history[0]['vitals'])
        new = self.ws.rerun_task(dict(self.record, request_id=uuid4().hex, id=task['id']), self.core)
        self.assertNotEqual(task['id'],new['id'])
        self.assertEqual(new['status'],'queued')
        self.dispatch()
        self.finish()
        self.assertEqual(len(self.ws.census.history(self.key, revision)),2)

    def test_new_stay_does_not_inherit_sample(self):
        revision = self.register()
        self.ws.save_editor_task(self.record, self.core)
        self.dispatch()
        self.ws.census.change(self.doc, dict(action='discharge',key=self.key,revision=revision))
        current = self.register()
        self.finish()
        self.assertFalse(self.ws.census.history(self.key,current))
        self.assertFalse(self.core.samples)

    def test_native_incremental_after_lift(self):
        from ward_patrol.zhongyi.pathfinding import coordinates
        engine = self.core.engine
        engine.queue('demo', '202-service', dwell_ticks=4)
        moves = 0
        for _ in range(115):
            engine.advance()
            car = engine.simulation.state['robots'][0]
            if moves < 2 and car['point'][0]==2 and not car['lift'] and car['job'] and len(car['path'])>8:
                engine.update_cart('cart', (2, *coordinates(car['path'][4][0])))
                moves += 1
        self.assertEqual(car['replan']['algorithm'], 'D* Lite')
        self.assertTrue(car['replan']['reused'])
        self.assertEqual(car['point'], car['home'])
        self.assertEqual(self.core.snapshot()['tasks'][0]['status'], 'completed')

    def test_trace(self):
        trace = self.ws.astar_trace(dict(map=self.doc, floor_id='F2', start=[-5,-4],
            model=self.models[0],service_id='201-service'))
        self.assertTrue(trace['steps'])
        self.assertTrue(trace['path'])
