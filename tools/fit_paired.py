"""Fit option values on paired rollouts, freeze on validation, then test once."""
import json
from concurrent.futures import ProcessPoolExecutor
from statistics import mean
from tools.paired_training import BASE, ROOT, N, bp, deep, episode, SUITES
from tools.evaluate_traffic_rules import RulesOnly

TEST = 7100000
SIZE = 128


def read(split, start, count):
    rows = [json.loads(l) for l in (ROOT/(split+".jsonl")).read_text().splitlines()]
    assert [(r["seed"],r["action"]) for r in rows]==[(s,a) for s in range(start,start+count) for a in range(N)]
    return [rows[i:i+N] for i in range(0,len(rows),N)]


def fit(groups, penalty):
    import numpy as np
    x = np.array([g[0]["obs"] for g in groups])
    y = np.array([[r["utility"] for r in g] for g in groups])
    # Within-seed advantages cancel shared layout difficulty. Shrink noisy slopes.
    y -= y.mean(axis=1,keepdims=True)
    return np.linalg.solve(x.T@x+penalty*np.eye(bp.DIM),x.T@y).T.tolist()


def select(groups, weights):
    return [g[bp.choose(weights,g[0]["obs"])] for g in groups]


def test(args):
    seed,name,weights = args
    suite = SUITES[seed%4]
    if name in ("rules","fixed_rules","batch_only"):
        controller = RulesOnly(BASE, ("team",))
        controller.batch_weights = weights
    elif name=="baseline":
        controller = None
    else:
        heads = (name,) if name in deep.HEADS else deep.HEADS
        controller = deep.Controller(dict(BASE,batch=weights) if weights else BASE,heads)
    metrics,_ = episode(seed,controller,suite=suite)
    if isinstance(controller,RulesOnly):
        assert not set(metrics["decisions"]).intersection(deep.HEADS)
    return dict(metrics,seed=seed,suite=suite)


def main():
    train = read("train",5000000,256)
    valid = read("validation",6000000,48)
    history = []
    candidates = []
    fixed = max(range(N),key=lambda a:mean(g[a]["utility"] for g in train))
    constant = [[float(i==fixed)]+[0.]*(bp.DIM-1) for i in range(N)]
    for size in range(16,257,16):
        def best_of(weights):
            rows = select(valid, weights)
            return (sum(r["completed"] for r in rows),mean(r["utility"] for r in rows))
        score,p,w = max((best_of(w),p,w) for p in (.3,1,4,16,64) for w in [fit(train[:size],p)])
        history.append(dict(update=len(history)+1,episodes=16*N,reward=round(score[1],4),penalty=p))
        if size>=128:
            candidates.append((score,size,p,w))
    score,size,p,weights = max(candidates)
    print("frozen",score,size,p,fixed,flush=True)
    report = dict(history=history,pretraining=800,selected=size//16,penalty=p,
                  constant=bp.ACTIONS[fixed],evaluation_seed=TEST,comparison={})
    with ProcessPoolExecutor(max_workers=12) as pool:
        for name in ("rules","combined","constant","previous","baseline",*deep.HEADS,"fixed_rules","batch_only"):
            w = {"combined":weights,"constant":constant,"fixed_rules":constant,"batch_only":weights}.get(name)
            rows = list(pool.map(test,[(s,name,w) for s in range(TEST,TEST+SIZE)]))
            report["comparison"][name]=rows
            print(name,sum(r["completed"] for r in rows),
                  [round(mean(r["ticks"]/4 for r in rows[i::4]),2) for i in range(4)],flush=True)
    tmp = ROOT/"actors.tmp"
    tmp.write_text(json.dumps(dict(BASE,batch=weights,report=report),ensure_ascii=False,allow_nan=False),encoding="utf8")
    tmp.replace(ROOT/"actors.json")


if __name__=="__main__":
    main()
