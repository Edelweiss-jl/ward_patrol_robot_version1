"""Small and large bedside robots sharing a lift and a cart diversion."""
import unittest
from copy import deepcopy

from ward_patrol.maps.templates import elevator_demo_map, _shaft_demo, _front, _object, _bed
from ward_patrol.maps.geometry import DEFAULT_MODELS, Planner
from ward_patrol_web.zhongyi_runtime import preview_routes, validate_patrol
from ward_patrol.zhongyi.ward import WardEngine


def clearance_map():
    doc = _shaft_demo(elevator_demo_map())
    doc.update(id='dual-clearance', version=1, name='双车跨层 · 窄门验收', template=False)
    lift = doc['elevators'][0]
    lift['shaft'].update(x=10, y=9, door_width=2)
    lift['default_width'] = 2
    for floor in doc['floors']:
        floor.update(width=20, height=16)
        floor['objects'] = [o for o in floor['objects'] if o['kind'] in ('elevator','waiting','exit')]
        for obj in floor['objects']:
            if obj['kind']=='elevator':
                obj.update(width=2, x=0, y=-1)
            else:
                obj.update(x=obj['x']+2, y=-3.5)
        if floor['id']=='F1':
            for i,x in enumerate((-7,7),1):
                _object(floor,'parking','P'+str(i),'P'+str(i),x,-4,1,1)
        else:
            _front(floor,'west',-5,2,10,1)
            _front(floor,'east',5,2,10,2.4)
            _object(floor,'wall','split','隔墙',0,5,6,.2,rotation=90)
            _bed(floor,'201',-5,6)
            _bed(floor,'202',5,6)
    cars = [dict(id='R'+str(i),model_id=m,floor_id='F1',parking_id='P'+str(i),
                 pose=[x,-4,0],enabled=True,color='blue')
            for i,(m,x) in enumerate([('small',-7),('large',7)],1)]
    return doc, deepcopy(DEFAULT_MODELS), cars


class ClearanceTests(unittest.TestCase):
    def test_native_task_limits(self):
        for change in (dict(service='manual'),dict(service='mqtt'),dict(deadline=1),
                       dict(release=1),dict(capabilities=['vitals'])):
            with self.assertRaises(ValueError):
                validate_patrol(dict(count=1,task={'service':'dwell',**change}))
        for count, period in ((2,0),(1,2)):
            with self.assertRaises(ValueError):
                validate_patrol(dict(count=count,period=period,task=dict(service='dwell')))

    def test_door_margin_height_and_lift(self):
        doc, models, cars = clearance_map()
        def routes():
            return [row['reachable'] for row in preview_routes(doc,models,cars)]
        self.assertEqual(routes(), [True,True,False,True])
        models[0]['margin'] = .2
        self.assertEqual(routes(), [False,True,False,True])
        models[0]['margin'] = .05
        door = next(o for o in doc['floors'][1]['objects'] if o['id']=='west-door')
        door['door_height'] = .4
        self.assertFalse(Planner(doc['floors'][1],models[0]).segment((-5,1),(-5,3)))
        self.assertEqual(routes(), [False,True,False,True])
        door['door_height'] = 2.1
        shaft = doc['elevators'][0]['shaft']
        for key, value in [('door_width',1.2),('length',1.3),('door_height',.9)]:
            original = shaft[key]
            shaft[key] = value
            self.assertEqual(routes(), [True,True,False,False])
            shaft[key] = original

    def test_cart_and_shared_lift(self):
        doc, models, cars = clearance_map()
        engine = WardEngine(doc,':memory:')
        self.addCleanup(engine.close)
        for i,model in enumerate(models,1):
            rid = engine.create_robot('F1',f'P{i}',model=model)
            engine.queue(str(i),f'20{i}-service',robot_id=rid,dwell_ticks=4)
        for tick in range(160):
            if tick == 3:
                engine.update_cart('cart',(1,7.5,12))
            engine.advance()
            self.assertLessEqual(len(engine.simulation.state['lifts']['showcase-lift']['riders']),1)
        events = [row[0] for row in engine.conn.execute('select kind from robot_events')]
        self.assertIn('重规划',events)
        self.assertNotIn('受阻',events)
        self.assertEqual(events.count('完成'),2)
        self.assertEqual(events.count('出梯释放'),4)
        for robot in engine.simulation.state['robots']:
            self.assertEqual(robot['point'],robot['home'])
