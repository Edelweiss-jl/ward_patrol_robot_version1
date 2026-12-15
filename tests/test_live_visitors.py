from tempfile import TemporaryDirectory
import unittest

from tools.ward_env import scenario, DEFAULT_MODELS
from ward_patrol.zhongyi import dispatch
from ward_patrol.zhongyi.pathfinding import coordinates, OBSTACLE_RADIUS
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime


class LiveVisitors(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        doc, cars, self.tasks, *_ = scenario(2,"mixed")
        self.core = ZhongyiRuntime(doc, DEFAULT_MODELS, cars[:3], directory.name)
        self.addCleanup(self.core.close)
        self.engine = self.core.engine

    def send(self, action, **kwargs):
        self.core.submit(dict(action=action,run_id=self.core.run_id,**kwargs))
        self.core.advance()
        self.assertEqual(self.core.events[-1]["event"],"command_applied",self.core.events[-1])

    def test_paused_commands_and_run_guard(self):
        self.send("random_obstacle",kind="cart",floor_id="F2")
        self.send("random_obstacle",kind="person",floor_id="F1")
        items = self.core.snapshot()["dynamic_obstacles"]
        self.assertEqual([item["floor_id"] for item in items],["F2","F1"])
        self.core.submit(dict(action="random_obstacle",kind="person",run_id="stale"))
        self.core.advance()
        self.assertEqual(self.core.events[-1]["event"],"command_rejected")
        self.assertEqual(self.core.snapshot()["dynamic_obstacles"],items)
        for item in items:
            self.send("remove_obstacle",id=item["id"])
        self.assertEqual(self.core.snapshot()["dynamic_obstacles"],[])

    def test_interrupted_ride_and_exit_reservation(self):
        key = self.engine.edit_scene("person",1,seed=7)
        for _ in range(180):
            self.engine.advance()
            lift = next(iter(self.engine.simulation.state["lifts"].values()))
            if lift.get("passenger"):
                break
        self.assertEqual(lift.get("passenger"),key)
        view = self.core.snapshot()
        self.assertEqual(view["elevators"][0]["passenger_id"],key)
        self.assertIsNone(view["dynamic_obstacles"][0]["floor_id"])
        point = lift["exit"]
        with self.assertRaises(ValueError):
            self.engine.update_cart("bad",(point[0],*coordinates(point)))
        self.send("remove_obstacle",id=key)
        for _ in range(30):
            self.engine.advance()
        lift = next(iter(self.engine.simulation.state["lifts"].values()))
        self.assertIsNone(lift["owner"])
        self.assertFalse(lift["remaining"])
        self.assertEqual(lift["floor"],point[0])

    def test_shared_lift_and_patrol(self):
        for i in range(4):
            self.engine.edit_scene("person",1+i%3,seed=20+i)
        for i,(bed,p,d) in enumerate(self.tasks):
            self.engine.queue(str(i),bed,priority=p,dwell_ticks=d)
        for _ in range(320):
            self.engine.advance()
            state = self.engine.simulation.state
            for lift in state["lifts"].values():
                self.assertFalse(lift.get("passenger") and lift["riders"])
            people = {tuple(p):OBSTACLE_RADIUS for p in state["pedestrians"].values()}
            for r in state["robots"]:
                if not r["lift"]:
                    self.assertTrue(dispatch.parked_clear(r["point"],people,dispatch.radius(r)))
        self.assertEqual([t["status"] for t in self.core.snapshot()["tasks"]],["completed"]*6)
        events = {r["kind"] for r in self.engine.conn.execute("SELECT kind FROM robot_events")}
        self.assertTrue({"进梯","行人进梯","行人出梯"}<=events)
