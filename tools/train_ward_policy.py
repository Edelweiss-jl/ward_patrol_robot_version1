"""Paired Monte Carlo rollouts on the native engine, with synthetic data only."""
import argparse
import json
import random
from statistics import mean

from ward_patrol.maps.geometry import DEFAULT_MODELS
from ward_patrol.maps.templates import modeling_showcase, _shaft_demo
from ward_patrol.zhongyi import learning
from ward_patrol.zhongyi.ward import WardEngine


def setup():
    doc = modeling_showcase()
    doc.update(id="offline", version=1)
    doc["floors"].append(json.loads(json.dumps(doc["floors"][2]).replace("F3", "F4")))
    _shaft_demo(doc)
    for floor in doc["floors"]:
        for obj in floor["objects"]:
            if obj["kind"] == "parking":
                obj.update(x=-5.5, y=-2.5)
    return doc


def rollout(context, seed, table):
    rng = random.Random(seed)
    engine = WardEngine(setup(), ":memory:")
    try:
        model = next(m for m in DEFAULT_MODELS if m["id"] == "small")
        for i in range(1, 4):
            engine.create_robot(f"F{i}", f"F{i}-parking", 100, 20, model)
        n = {"single": 1, "cart": 1, "batch": 9, "peer": 9, "combined": 9}[context]
        beds = rng.sample(sorted(engine.services), n)
        if context == "cart":
            beds = ["F1-bed-east-1-service"]
        for j, bed in enumerate(beds):
            engine.queue(str(j), bed, priority=3-j//3, dwell_ticks=rng.randint(4, 12))
        sim = engine._load()
        sim.training_table = table
        sim.state["learning"] = dict(dispatch=context in ("single", "batch", "combined"),
                                     avoidance=context in ("peer", "cart", "combined"))
        duration = rng.choice([1, 2, 3, 16])
        for tick in range(480):
            if context == "cart" and tick in (3, 3 + duration):
                robot = sim.state["robots"][0]
                sim.state["blocks"] = [robot["path"][3][0]] if tick == 3 else []
                robot["check_route"] = True
            sim.advance()
            if not any(r["job"] for r in sim.state["robots"]) and not engine.conn.execute(
                    "SELECT 1 FROM robot_jobs WHERE status!='completed'").fetchone():
                break
        done = list(engine.conn.execute("SELECT tick,priority FROM robot_events e JOIN robot_jobs j "
                                        "ON e.job_id=j.id WHERE e.kind='完成'"))
        energy = sum(100-r["battery"] for r in sim.state["robots"])
        reward = sum(1000 - t*p/3 for t, p in done) - tick - energy
        decisions = engine.conn.execute("SELECT count(*) FROM robot_events WHERE kind='学习策略'").fetchone()[0]
        return reward, len(done), tick+1, decisions
    finally:
        engine.close()


def train(samples):
    values = {}
    for context, arms in learning.ARMS.items():
        returns = {arm: [] for arm in arms}
        for seed in range(samples):
            for arm in arms:
                forced = {context: {a: int(a == arm) for a in arms}}
                score, _, _, decisions = rollout(context, seed, forced)
                if decisions:
                    returns[arm].append(score)
        if not all(returns.values()):
            raise ValueError(f"No decisions for {context}, increase --samples")
        values[context] = {a: round(mean(scores), 5) for a, scores in returns.items()}
        print(context, len(returns[arms[0]]), values[context], flush=True)
    return values


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--evaluate", action="store_true")
    args = parser.parse_args()
    if args.evaluate:
        if not learning.VALUES:
            parser.error("Train a policy first")
        for context in (*learning.ARMS, "combined"):
            for name, table in (("baseline", {}), ("learned", learning.VALUES)):
                runs = [rollout(context, 1000+i, table) for i in range(args.samples)]
                print(context, name, "completed", sum(r[1] for r in runs), "mean ticks",
                      round(mean(r[2] for r in runs), 2), "decisions", sum(r[3] for r in runs), flush=True)
    else:
        result = dict(version=1, samples=args.samples, values=train(args.samples))
        learning.MODEL.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
