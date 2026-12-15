"""Full-information contextual bandit. Evaluate every option with common random numbers."""
import json
from concurrent.futures import ProcessPoolExecutor
from statistics import mean
from ward_patrol.zhongyi import deep, batch_policy as bp, dispatch
from tools.ward_env import episode, SUITES

ROOT = deep.ROOT/"paired"
BASE = deep.load_model(deep.ROOT/"traffic"/"actors.json")
N = len(bp.ACTIONS)


def utility(row):
    return -(160*(6-row["completed"]) + row["ticks"]/4 + .025*row["waits"]
             + 4*row["blocked"] + .04*row["energy"])


class Probe(deep.Controller):
    def coordinate(self, sim, jobs):
        if sim.state["tick"] == 1:
            self.obs = bp.features(sim, dispatch.pending_jobs(sim.conn, sim.id))
        super().coordinate(sim, jobs)


def trial(args):
    seed, action = args
    weights = [[float(i==action)]+[0.]*(bp.DIM-1) for i in range(N)]
    controller = Probe(dict(BASE, batch=weights))
    row,_ = episode(seed,controller,suite=SUITES[seed%4])
    row.pop("decisions")
    return dict(seed=seed, action=action, obs=controller.obs, utility=utility(row), **row)


def collect():
    ROOT.mkdir(exist_ok=True)
    with ProcessPoolExecutor(max_workers=12) as pool:
        for name,start,size in [("train",5000000,256), ("validation",6000000,48)]:
            path = ROOT/(name+".jsonl")
            with path.open("w",encoding="utf8") as f:
                for i in range(start,start+size,16):
                    rows = list(pool.map(trial, [(s,a) for s in range(i,i+16) for a in range(N)]))
                    for row in rows:
                        print(json.dumps(row),file=f)
                    f.flush()
                    print(i, [round(mean(r["ticks"] for r in rows[a::N]),1) for a in range(N)],flush=True)


if __name__=="__main__":
    collect()
