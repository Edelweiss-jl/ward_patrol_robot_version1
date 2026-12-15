"""Shared landing regression for the four-floor bedside patrol."""
import json
import unittest
from itertools import combinations

from ward_patrol.maps.geometry import DEFAULT_MODELS
from ward_patrol.maps.templates import modeling_showcase, _shaft_demo
from ward_patrol.zhongyi import dispatch
from ward_patrol.zhongyi.ward import WardEngine


class LandingTraffic(unittest.TestCase):
    def fleet(self):
        doc = modeling_showcase()
        doc.update(id="traffic", version=1)
        doc["floors"].append(json.loads(json.dumps(doc["floors"][2]).replace("F3-", "F4-")))
        doc["floors"][-1]["id"] = "F4"
        _shaft_demo(doc)
        for floor in doc["floors"]:
            for obj in floor["objects"]:
                if obj["kind"] == "parking":
                    obj.update(x=-5.5, y=-2.5)
        engine = WardEngine(doc, ":memory:")
        self.addCleanup(engine.close)
        model = next(m for m in DEFAULT_MODELS if m["id"] == "small")
        cars = [engine.create_robot(f"F{i}", f"F{i}-parking", model=model) for i in range(1, 4)]
        return engine, cars

    def finish(self, engine, count):
        for _ in range(589):
            engine.advance()
            state = engine.simulation.state
            self.assertLessEqual(len(state["lifts"]["showcase-lift"]["riders"]), 1)
            for a, b in combinations(state["robots"], 2):
                if not a["lift"] and not b["lift"]:
                    self.assertTrue(dispatch.parked_clear(a["point"], {tuple(b["point"]): dispatch.radius(b)},
                                                          dispatch.radius(a)))
        self.assertEqual(engine.conn.execute("SELECT count(*) FROM robot_jobs WHERE status='completed'").fetchone()[0], count)
        self.assertEqual(engine.conn.execute("SELECT count(*) FROM robot_events WHERE kind='完成'").fetchone()[0], count)
        for robot in state["robots"]:
            self.assertEqual(robot["point"], robot["home"])

    def test_opposing_lobby_traffic(self):
        for bound in (True, False):
            with self.subTest(bound=bound):
                engine, cars = self.fleet()
                for priority, floors in enumerate(((3, 1, 4), (2, 4, 2), (4, 3, 1)), 1):
                    for car, floor, bed in zip(cars, floors, ("west-1", "west-2", "east-1")):
                        engine.queue(f"{priority}-{car}", f"F{floor}-bed-{bed}-service",
                                     robot_id=car if bound else None, priority=priority, dwell_ticks=12)
                self.finish(engine, 9)
                self.assertFalse(engine.conn.execute("SELECT 1 FROM robot_events WHERE kind='受阻'").fetchone())
                first = engine.conn.execute("SELECT job_id FROM robot_events WHERE kind='派车' ORDER BY id LIMIT 3")
                self.assertEqual({r[0] for r in first}, {7, 8, 9})

    def test_resume_legacy_opposing_pair(self):
        engine, cars = self.fleet()
        engine.queue("out", "F3-bed-west-2-service", robot_id=cars[1])
        engine.queue("in", "F1-bed-east-1-service", robot_id=cars[2])
        engine.advance()
        with engine._mutation() as sim:
            for robot, x in zip(sim.state["robots"][1:], (8.5, 6.5)):
                robot.update(point=[3, x, 17.5], blocked=True, path=[])
                sim.update(sim.jobs()[robot["job"]], status="blocked", reason="通行资源持续占用，请调整障碍或车辆任务后重试。")
            sim.save()
        self.finish(engine, 2)
        self.assertEqual(engine.conn.execute("SELECT count(*) FROM robot_events WHERE kind='恢复'").fetchone()[0], 2)
