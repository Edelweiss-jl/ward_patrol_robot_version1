from tempfile import TemporaryDirectory
from pathlib import Path
import unittest

from tools.train_ward_policy import rollout, setup
from ward_patrol.maps.geometry import DEFAULT_MODELS
from ward_patrol.zhongyi import learning
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime


class LearnedPolicyTests(unittest.TestCase):
    def test_missing_or_invalid_model(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "broken.json"
            self.assertFalse(learning.load(path))
            path.write_text('{"version":1,"values":{"batch":{}}}')
            self.assertFalse(learning.load(path))
        self.assertTrue(learning.VALUES)

    def test_runtime_controls_and_binding(self):
        cars = [dict(id=f"R{i}", model_id="small", floor_id=f"F{i}", parking_id=f"F{i}-parking")
                for i in range(1, 4)]
        with TemporaryDirectory() as folder:
            core = ZhongyiRuntime(setup(), DEFAULT_MODELS, cars, folder)
            try:
                command = dict(action="set_learning", dispatch=True, avoidance=True)
                core.submit(dict(command, run_id="stale"))
                core.advance()
                self.assertEqual(core.events[-1]["event"], "command_rejected")
                self.assertFalse(core.snapshot()["learning"].get("dispatch"))
                core.submit(dict(command, run_id=core.run_id))
                core.advance()
                self.assertTrue(core.snapshot()["learning"]["avoidance"])
                car = next(iter(core.aliases))
                core.engine.queue("bound", "F4-bed-west-1-service", robot_id=car)
                core.engine.advance()
                self.assertEqual(core.snapshot()["tasks"][0]["robot_id"], "R1")
                self.assertFalse(core.snapshot()["learning"].get("dispatch_count"))
            finally:
                core.close()

    def test_cart_and_batch(self):
        for arm in ("wait", "detour"):
            table = {"cart": {a: int(a == arm) for a in learning.ARMS["cart"]}}
            _, done, _, decisions = rollout("cart", 1000, table)
            self.assertEqual((done, decisions), (1, 1))
        _, done, _, decisions = rollout("combined", 1000, learning.VALUES)
        self.assertEqual(done, 9)
        self.assertGreater(decisions, 0)
