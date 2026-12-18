import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tools.ward_env import scenario
from ward_patrol.zhongyi import deep
from ward_patrol_web.training_demo import demo
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime
from ward_patrol.maps.geometry import DEFAULT_MODELS


class DeepTests(unittest.TestCase):
    def test_seed_and_replay(self):
        self.assertEqual(scenario(3), scenario(3))
        self.assertNotEqual(scenario(3)[2], scenario(4)[2])
        data = demo()
        self.assertEqual(data["total"], len(data["snapshots"]))
        expected = deep.MODEL["report"]["comparison"]["combined"][0]
        self.assertEqual(data["metrics"], expected)
        self.assertGreater(len({tuple(x["xy"]) for frame in data["snapshots"]
                                for x in frame["dynamic_obstacles"]}), 1)
        self.assertTrue(all(len(frame["elevators"][0]["occupant_robot_ids"]) <= 1
                            for frame in data["snapshots"]))
        self.assertTrue(any(frame["perception"]["R1"]["scan"] for frame in data["snapshots"]))

    def test_mask_and_controls(self):
        doc, cars, tasks, _, _ = scenario(3)
        with TemporaryDirectory() as folder:
            core = ZhongyiRuntime(doc, DEFAULT_MODELS, cars, folder)
            try:
                cmd = dict(action="set_learning", dispatch=False, avoidance=False, run_id=core.run_id)
                core.submit(dict(cmd, heads=["unknown"]))
                core.advance()
                self.assertEqual(core.events[-1]["event"], "command_rejected")
                core.submit(dict(cmd, heads=list(deep.HEADS)))
                core.advance()
                self.assertEqual(core.snapshot()["learning"]["heads"], list(deep.HEADS))
                identity = next(iter(core.aliases))
                core.engine.queue("urgent", tasks[0][0], priority=3, robot_id=identity)
                core.engine.queue("second", tasks[1][0], priority=1)
                core.engine.advance()
                self.assertEqual(core.snapshot()["tasks"][0]["robot_id"], "R1")
                self.assertNotEqual(core.snapshot()["tasks"][1]["robot_id"], "R1")
                self.assertEqual(core.snapshot()["learning"]["stats"]["dispatch"]["count"], 1)
            finally:
                core.close()

    def test_invalid_model(self):
        self.assertIsNotNone(deep.MODEL)
        with TemporaryDirectory() as directory:
            path = Path(directory)/"test.json"
            bad = dict(deep.MODEL, local=[])
            path.write_text(json.dumps(bad), encoding="utf8")
            self.assertIsNone(deep.load_model(path))

    @unittest.skipUnless(importlib.util.find_spec("torch"), "training extras")
    def test_masked_ppo_updates_and_export(self):
        from tools.train_deep import Trainer, distribution, torch
        torch.manual_seed(42)
        trainer = Trainer()
        torch.set_num_threads(1)
        rows = torch.rand(3, deep.DIM)
        mask = torch.tensor([True, False, True])
        self.assertEqual(distribution(trainer.actors["dispatch"], rows, mask).probs[1], 0.)
        for seed in (42, 43):
            trainer.collect(seed)
        before = trainer.export()
        counts = trainer.update()
        after = trainer.export()
        for head in deep.HEADS:
            self.assertGreaterEqual(counts[head], 2)
            self.assertNotEqual(before[head], after[head])
            self.assertAlmostEqual(deep.score(after[head], rows[0].tolist()),
                                   trainer.actors[head](rows[0]).item(), places=5)
