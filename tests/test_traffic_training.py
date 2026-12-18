import unittest
from ward_patrol.zhongyi import deep
from tools.ward_env import SUITES, scenario, episode
from tools.traffic_rollout import run
from ward_patrol_web.training_demo import demo


class TrafficTests(unittest.TestCase):
    def test_training_dimensions(self):
        for suite in SUITES:
            doc, cars, tasks, _, _ = scenario(123, suite)
            self.assertEqual(len(doc["floors"]), 4)
            self.assertEqual(len(cars), {"mixed":4, "rush":5}.get(suite,3))
            walls = [o for f in doc["floors"] for o in f["objects"] if "-wing-" in o["id"]]
            self.assertEqual(len(walls), 12 if suite in ("mixed","maze") else 0)
            if suite in ("mixed","rush"):
                self.assertEqual(sum(b.startswith("F4-") and p == 3 for b,p,_ in tasks),4)

    def test_moving_people_and_replay(self):
        data = demo("crossing", "combined")
        traces = {}
        for frame in data["snapshots"]:
            for p in frame["dynamic_obstacles"]:
                self.assertEqual(p["kind"],"person")
                traces.setdefault(p["id"], set()).add(tuple(p["xy"]))
        self.assertGreaterEqual(len(traces),4)
        self.assertGreaterEqual(sum(len(t)>1 for t in traces.values()),3)
        self.assertEqual(data["metrics"], next(r for r in deep.MODEL["report"]["comparison"]["combined"]
                                               if r["suite"]=="crossing"))
        with self.assertRaises(ValueError):
            demo("unknown")

    def test_fifo_cleanup_and_remote_return(self):
        def capture(doc,cars,sim,tasks):
            robots = {r["id"]:r for r in sim.state["robots"]}
            for lift in sim.state["lifts"].values():
                for item in lift["queue"]:
                    self.assertTrue(robots[item["robot"]]["path"])
                self.assertLessEqual(len(lift["riders"]),1)
        for seed in (2000020,3000000,3000002):
            result,_ = episode(seed,deep.Controller(deep.MODEL),capture,suite=SUITES[seed%4])
            self.assertEqual(result["completed"],6)

    def test_worker_five_car_mask(self):
        args = (10002,"train",deep.MODEL)
        result, samples = run(args)
        self.assertEqual(result["suite"],"rush")
        dispatch = [row for row in samples if row[0]=="dispatch"]
        self.assertTrue(dispatch)
        for _,rows,mask,chosen,*_ in dispatch:
            self.assertEqual(len(rows),5)
            self.assertTrue(mask[chosen])
        self.assertTrue(any(not all(row[2]) for row in dispatch))
