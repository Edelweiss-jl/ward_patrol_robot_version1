"""CPU workers for native ward rollouts. No Torch dependency in child processes."""
from math import exp, log
from random import Random

from tools.ward_env import episode, SUITES
from ward_patrol.zhongyi import deep


def central(sim):
    state = sim.state
    cars = state["robots"]
    obs = [state["tick"]/320, len(state.get("pedestrians", {}))/5, len(sim.jobs())/len(cars)]
    features = [[r["point"][0]/4, r["point"][1]/30, r["point"][2]/30, r["battery"]/100,
                 min(r["wait"]/12, 1.), float(bool(r["lift"])), len(r["path"])/80] for r in cars]
    lift = next(iter(state["lifts"].values()))
    return [*obs, *features[0], *features[1], *(sum(col)/len(col) for col in zip(*features[2:])),
            lift["floor"]/4, len(lift["queue"])/len(cars), lift["remaining"]/20]


def run(args):
    seed, name, model = args
    suite = SUITES[seed % len(SUITES)]
    rng = Random(13*seed+7)
    trace = []
    def sample(sim, head, rows, mask, robot):
        logits = [deep.score(model[head], row) if ok else -float("inf") for row,ok in zip(rows,mask)]
        peak = max(logits)
        weights = [exp(x-peak) for x in logits]
        choice = rng.choices(range(len(rows)), weights)[0]
        obs = central(sim) if head == "team" else [
            sum(col)/sum(mask) for col in zip(*(r for r,m in zip(rows,mask) if m))]
        if head == "dispatch":
            pad = 5-len(rows)
            rows = rows+[[0.]*deep.DIM]*pad
            mask = mask+[False]*pad
        trace.append((sim.state["tick"]-1, head, rows, mask, choice, log(weights[choice]/sum(weights)), obs))
        return choice
    heads = (name,) if name in deep.HEADS else deep.HEADS
    controller = deep.Controller(model, heads, sample if name=="train" else None) if model else None
    metrics, rewards = episode(seed, controller, suite=suite)
    metrics.update(suite=suite, seed=seed)
    returns = [0.]*(len(rewards)+1)
    for i in reversed(range(len(rewards))):
        returns[i] = rewards[i]+.993*returns[i+1]
    return metrics, [(h,*row,returns[t]/10) for t,h,*row in trace]
