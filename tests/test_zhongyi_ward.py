"""Bedside inspection driven by the Zhongyi engine, without EditableRuntime."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tests.test_stage4 import setup
from ward_patrol.zhongyi.lidar import RangeSensor
from ward_patrol.zhongyi.pathfinding import Navigation, Rectangle
from ward_patrol.zhongyi.ward import WardEngine


class ZhongyiWardTest(unittest.TestCase):
    def test_multiple_open_engines_do_not_overwrite_fleet(self):
        document, _, _ = setup()
        with TemporaryDirectory() as directory:
            database = str(Path(directory) / "ward.sqlite3")
            first = WardEngine(document, database)
            second = WardEngine(document, database)
            try:
                one = first.create_robot("F1", "F1-parking")
                with self.assertRaises(ValueError):
                    second.create_robot("F1", "F1-parking")
                two = second.create_robot("F2", "F2-parking")
                first.queue("second-car", "F2-bed-service", robot_id=two)
                first.advance()
                self.assertNotEqual(one, two)
                self.assertEqual({robot["id"] for robot in first.simulation.state["robots"]}, {one,two})
            finally:
                first.close()
                second.close()

    def test_native_navigation_honours_direction_and_lane_occupancy(self):
        common = dict(id="lane", kind="area", area_type="aisle", height=0,
                      x=3., y=2.25, length=2., width=1., angle=0.)
        start, inside, other = (1, 2, 4), (1, 4, 4), (1, 7, 4)
        for rule in ("one_way", "single_lane"):
            nav = Navigation(dict(length=8., width=5., objects=[dict(common, ward_rule=rule)]))
            self.assertTrue(nav.passable(start, inside))
            if rule == "one_way":
                self.assertFalse(nav.passable(inside, start))
            else:
                self.assertFalse(nav.passable(start, inside, traffic=(other,)))
                self.assertTrue(nav.passable(inside, start, traffic=(other,)))

    def test_range_sensor_reports_nearest_surface_without_navigation_padding(self):
        sensor = RangeSensor('R1', dict(range=4, fov=90, rays=9, dropout=0, noise=0,
                                       delay=.25, frequency=4))
        sensor.update_pose(dict(point=(1,1,1)))
        wall = Rectangle(dict(id='wall', kind='obstacle', x=2.25, y=.75,
                              length=.2, width=1, angle=0))
        cart = Rectangle(dict(id='cart', kind='obstacle', x=1.55, y=.75,
                              length=.2, width=.4, angle=0))
        shapes = [('solid',wall),('obstacle',cart)]
        floor = dict(id='F1',width=4,height=4)
        sensor.observe(15,shapes,floor)
        self.assertIsNone(sensor.scan)
        sensor.observe(30,shapes,floor)
        forward = sensor.scan['beams'][4]
        self.assertEqual(forward['kind'],'obstacle')
        self.assertAlmostEqual(forward['end'][0],-.55)
        sensor.update_pose(dict(point=(2,1,1)))
        self.assertIsNone(sensor.scan)

    def test_native_dispatch_resumes_mid_ride_and_finishes_bedside_job(self):
        document, _, _ = setup()
        with TemporaryDirectory() as directory:
            database = str(Path(directory) / "ward.sqlite3")
            engine = WardEngine(document, database)
            try:
                robot = engine.create_robot("F1", "F1-parking")
                job = engine.queue("bedside-demo", "F2-bed-service", robot_id=robot, dwell_ticks=3)
                self.assertEqual(engine.queue("bedside-demo", "F2-bed-service",
                                              robot_id=robot, dwell_ticks=3), job)
                with self.assertRaises(ValueError):
                    engine.queue("bedside-demo", "F1-bed-service", robot_id=robot, dwell_ticks=3)
                for _ in range(120):
                    engine.advance()
                    if engine.simulation.state["robots"][0]["lift"]:
                        break
                else:
                    self.fail("Zhongyi did not board the elevator")
            finally:
                engine.close()
            engine = WardEngine(document, database)
            try:
                for _ in range(120):
                    engine.advance()
                    result = engine.conn.execute("SELECT status,robot FROM robot_jobs WHERE id=?",
                                                 (job,)).fetchone()
                    if result["status"] == "completed":
                        break
                self.assertEqual(tuple(result), ("completed", robot))
                events = [row["kind"] for row in engine.conn.execute(
                    "SELECT kind FROM robot_events WHERE job_id=? ORDER BY id", (job,))]
                self.assertLess(events.index("进梯"), events.index("出梯释放"))
                self.assertLess(events.index("出梯释放"), events.index("到站"))
                self.assertLess(events.index("到站"), events.index("完成"))
                self.assertEqual(engine.simulation.state["robots"][0]["point"][0], 2)
            finally:
                engine.close()
