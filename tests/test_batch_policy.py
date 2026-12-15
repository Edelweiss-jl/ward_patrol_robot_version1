import unittest
from tools.paired_training import utility
from tools.ward_env import scenario
from ward_patrol.zhongyi import deep, batch_policy as bp, dispatch
from ward_patrol.zhongyi.ward import WardEngine
from ward_patrol_web.training_demo import demo


class BatchTests(unittest.TestCase):
    def test_reward(self):
        ref = dict(completed=6,ticks=120,waits=30,energy=60,blocked=0)
        for key,value in dict(completed=5,ticks=121,waits=31,energy=61,blocked=1).items():
            self.assertLess(utility(dict(ref,**{key:value})),utility(ref))

    def test_stable_priority_and_expiry(self):
        doc,cars,tasks,*_ = scenario(50,"rush")
        engine = WardEngine(doc,":memory:")
        self.addCleanup(engine.close)
        for i,(bed,p,d) in enumerate(tasks):
            engine.queue(str(i),bed,priority=p,dwell_ticks=d)
        sim = engine._load()
        pending = dispatch.pending_jobs(sim.conn,sim.id)
        for action in range(len(bp.ACTIONS)):
            sim.state.pop("batch_plan",None)
            weights = [[float(i==action)]+[0.]*(bp.DIM-1) for i in range(len(bp.ACTIONS))]
            ordered,chosen = bp.plan(sim,pending,weights)
            self.assertEqual(action,chosen)
            self.assertEqual([j["priority"] for j in ordered],[j["priority"] for j in pending])
            self.assertCountEqual([j["id"] for j in ordered],[j["id"] for j in pending])
            self.assertEqual(bp.plan(sim,ordered[1:],weights)[0],ordered[1:])
            sim.state["tick"]+=72
            self.assertEqual(bp.plan(sim,pending,weights),(pending,0))

    def test_reference_is_unlearned_and_replay_matches(self):
        comparison = deep.MODEL["report"]["comparison"]
        self.assertTrue(all(not r["decisions"] for r in comparison["rules"]))
        self.assertEqual(demo("mixed","rules")["metrics"],comparison["rules"][0])
        for rows in comparison.values():
            self.assertEqual([(r["seed"],r["suite"]) for r in rows],
                             [(r["seed"],r["suite"]) for r in comparison["rules"]])
