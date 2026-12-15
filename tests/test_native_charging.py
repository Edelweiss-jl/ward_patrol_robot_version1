import unittest
from tempfile import TemporaryDirectory

from ward_patrol.maps.geometry import DEFAULT_MODELS, validate
from ward_patrol.maps.templates import elevator_demo_map, _shaft_demo
from ward_patrol.zhongyi.ward import WardEngine
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime


def charging_map(rate=100):
    doc = _shaft_demo(elevator_demo_map())
    doc['version'] = 1
    # Force the shared dock path in these tests, including the unreachable case.
    next(p for p in doc['floors'][0]['objects'] if p['kind']=='parking')['parking_charge'] = False
    dock = next(p for p in doc['floors'][1]['objects'] if p['kind']=='parking')
    dock.update(y=0, charger=dict(number='C2',rate=rate))
    return doc


class NativeChargingTests(unittest.TestCase):
    def test_home_charging_is_default_and_respects_threshold(self):
        doc = _shaft_demo(elevator_demo_map())
        doc["version"]=1
        point=next(p for p in doc["floors"][0]["objects"] if p["kind"]=="parking")
        point["parking_rate"]=60
        for initial,threshold,charging in [(50,50,True),(51,50,False),(65,70,True),(0,0,True),(100,100,False)]:
            with self.subTest(initial=initial), TemporaryDirectory() as root:
                car=dict(id="R1",model_id="small",floor_id="F1",parking_id="F1-parking",
                         battery_percent=initial, parking_charge_percent=threshold)
                core=ZhongyiRuntime(doc,DEFAULT_MODELS,[car],root)
                try:
                    core.engine.advance()
                    robot=core.snapshot()["robots"][0]
                    self.assertEqual(robot["status"]=="charging",charging)
                    self.assertEqual(robot["battery_percent"],initial+(.25 if charging else 0))
                    if charging:
                        self.assertEqual(robot["charger"]["id"],car["parking_id"])
                        self.assertEqual(robot["charger"]["target"],100)
                finally:
                    core.close()

    def test_return_charge_to_full(self):
        doc=_shaft_demo(elevator_demo_map())
        doc["version"]=1
        engine=self.engine(doc,51)
        engine.queue("trip","F1-bed-service")
        for _ in range(900):
            engine.advance()
        car=engine.simulation.state["robots"][0]
        events=[r[0] for r in engine.conn.execute("SELECT kind FROM robot_events ORDER BY id")]
        self.assertLess(events.index("完成"),events.index("开始充电"))
        self.assertEqual(events.count("充电完成"),1)
        self.assertEqual(car["battery"],100)
        self.assertEqual(tuple(car["point"]),tuple(car["home"]))
        self.assertNotIn("dock",car)

    def test_live_speed_only_changes_drive_distance(self):
        with TemporaryDirectory() as root:
            car=dict(id="R1",model_id="small",floor_id="F1",parking_id="F1-parking")
            core=ZhongyiRuntime(charging_map(),DEFAULT_MODELS,[car],root)
            try:
                core.engine.queue("speed","F1-bed-service")
                core.engine.advance()
                def steps_left():
                    return len(core.engine.simulation.state["robots"][0]["path"])
                for speed,expected in [(.5,1),(1,2),(2,4)]:
                    before=steps_left()
                    core.submit(dict(action="set_drive_speed",speed=speed,run_id=core.run_id))
                    core.advance()
                    for _ in range(4):
                        core.engine.advance()
                    self.assertEqual(before-steps_left(),expected)
                    self.assertEqual(core.snapshot()["drive_speed"],speed)
                    self.assertEqual(core.speed,1)
                for bad in [0,3,True,float('nan')]:
                    with self.assertRaises(ValueError):
                        core.engine.set_drive_speed(bad)
            finally:
                core.close()

    def engine(self, doc, initial=20):
        engine = WardEngine(doc, ':memory:')
        self.addCleanup(engine.close)
        engine.create_robot('F1','F1-parking',initial,20,DEFAULT_MODELS[0])
        return engine

    def test_validation_and_dedicated_parking(self):
        doc = charging_map()
        self.assertTrue(validate(doc)['valid'])
        engine = self.engine(doc)
        with self.assertRaises(ValueError):
            engine.create_robot('F2','F2-parking',model=DEFAULT_MODELS[0])
        for rate in (-1, 0, 101, '30', True):
            self.assertFalse(validate(charging_map(rate))['valid'])

    def test_cross_floor_charge_resume(self):
        with TemporaryDirectory() as root:
            car = dict(id='R1',model_id='small',floor_id='F1',parking_id='F1-parking',battery_percent=20)
            core = ZhongyiRuntime(charging_map(),DEFAULT_MODELS,[car],root)
            try:
                core.submit(dict(action='publish_patrols', records=[dict(id='task',count=1,
                    task=dict(service='dwell'), beds=['F1-bed-service'])]))
                core.submit(dict(action='resume'))
                for _ in range(15):
                    core.advance()
                self.assertEqual(core.snapshot()['chargers'][0]['robot_id'],'R1')
                for _ in range(300*15):
                    core.advance()
                    if core.snapshot()['tasks'][0]['status']=='completed':
                        break
                events = [event['event'] for event in core.events]
                order = [events.index(x) for x in ('预约充电桩','elevator_departed','开始充电',
                                                    '充电完成','释放充电桩','task_assigned','task_completed')]
                self.assertEqual(order, sorted(order))
                self.assertEqual(core.snapshot()['chargers'][0]['phase'],'free')
            finally:
                core.close()

    def test_route_budget_preempts_before_low_battery_threshold(self):
        engine = self.engine(charging_map(), 27)
        engine.queue('long-route','F2-bed-service')
        engine.advance()
        car = engine.simulation.state['robots'][0]
        self.assertGreater(car['charge_target'],27)
        self.assertFalse(car['job'])
        engine.advance()
        self.assertEqual(engine.simulation.state['robots'][0]['dock']['phase'],'to_charger')
        for _ in range(300):
            engine.advance()
        self.assertEqual(engine.conn.execute('SELECT status FROM robot_jobs').fetchone()[0],'completed')

    def test_rate_and_local_priority(self):
        doc = charging_map(100)
        doc['floors'][0]['objects'].append(dict(id='local',kind='parking',x=4,y=-2,width=.6,
            height=.6,rotation=0,charger=dict(number='C1',rate=30)))
        engine = self.engine(doc)
        for _ in range(80):
            engine.advance()
            car = engine.simulation.state['robots'][0]
            self.assertEqual(car['dock']['id'],'local')
            if car['status']=='充电中':
                break
        self.assertEqual(car['status'],'充电中')
        engine.advance()
        self.assertAlmostEqual(engine.simulation.state['robots'][0]['battery']-car['battery'],30/240)

    def test_exclusive_reservation(self):
        doc = charging_map()
        doc['floors'][0]['objects'].append(dict(id='other',kind='parking',parking_charge=False,x=4,y=-2,width=.6,height=.6,rotation=0))
        engine = self.engine(doc)
        engine.create_robot('F1','other',20,20,DEFAULT_MODELS[0])
        engine.advance()
        a,b=engine.simulation.state['robots']
        self.assertTrue(a['dock'])
        self.assertIn('charge_wait',b)
        for _ in range(500):
            engine.advance()
            self.assertLessEqual(sum(bool(r.get('dock')) for r in engine.simulation.state['robots']),1)
        self.assertTrue(all(r['battery']>50 for r in engine.simulation.state['robots']))

    def test_unreachable_dock_and_no_phantom_power(self):
        engine = self.engine(charging_map(),1)
        for _ in range(20):
            engine.advance()
        car = engine.simulation.state['robots'][0]
        self.assertEqual(car['battery'],1)
        self.assertIn('charge_wait',car)
        self.assertNotIn('dock',car)
