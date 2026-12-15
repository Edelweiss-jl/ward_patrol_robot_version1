"""Contextual policy over safe scheduling options. No training dependency at runtime."""
from collections import Counter

ACTIONS = ("原顺序", "同层接续", "远近交错", "近远交错", "单车接续", "远端优先")
DIM = 10


def features(sim, pending):
    cars = sim.state["robots"]
    targets = [sim.nav.objects[j["destination"]] for j in pending]
    levels = Counter(o["floor"] for o in targets)
    supply = Counter(r["point"][0] for r in cars)
    missing = [o for o in targets if not supply[o["floor"]]]
    return [1., len(cars)-3, len(levels)/4, max(levels.values())/4,
            len(missing)/4, sum(n>1 for n in levels.values())/3,
            sum(o["x"] for o in missing)/40, len(sim.state.get("pedestrians", {}))/5,
            sum(j["priority"]==3 for j in pending)/4,
            sum(levels[f]>0 and supply[f]==1 for f in supply)/3]


def choose(weights, obs):
    return max(range(len(weights)), key=lambda i: sum(x*w for x,w in zip(obs,weights[i])))


def plan(sim, pending, weights):
    state = sim.state
    ids = {j["id"] for j in pending}
    plan = state.get("batch_plan", {})
    if not ids.intersection(plan.get("ids", [])):
        obs = features(sim, pending)
        action = choose(weights, obs)
        plan = state["batch_plan"] = dict(action=action, ids=sorted(ids), start=state["tick"])
        info = state.setdefault("deep_stats", {}).setdefault("batch", {"count":0})
        info.update(count=info["count"]+1, last=ACTIONS[action])
    action = plan["action"]
    if not action or state["tick"]-plan["start"] >= 72:
        return pending, 0
    if "order" in plan:
        rank = {k:i for i,k in enumerate(plan["order"])}
        return sorted(pending,key=lambda j:(-j["priority"],rank.get(j["id"],len(rank)))), action
    groups = {}
    for j in pending:
        obj = sim.nav.objects[j["destination"]]
        groups.setdefault((j["priority"], obj["floor"]), []).append(j)
    if action >= 2:
        for (_, floor), group in groups.items():
            lift = next((o for o in sim.nav.lifts.values() if floor in o["stops"]), None)
            x = lift["x"] if lift else 0
            group.sort(key=lambda j: abs(sim.nav.objects[j["destination"]]["x"]-x))
            if action in (2,3) and len(group)>2:
                ordered = []
                while group:
                    ordered.append(group.pop(-1 if (len(ordered)+action)%2==0 else 0))
                group.extend(ordered)
            elif action in (2,5):
                group.reverse()
    ordered = [groups[j["priority"],sim.nav.objects[j["destination"]]["floor"]].pop(0)
               for j in pending]
    plan["order"] = [j["id"] for j in ordered]
    return ordered, action


def reserve(sim, job, options, action):
    floor = options[0][3]["finish"][0]
    if any(o[2]["point"][0]==floor for o in options):
        return False
    active = sum(j["status"]=="running" and sim.nav.objects[j["destination"]]["floor"]==floor
                 for j in sim.jobs().values())
    return active >= (1 if action==4 or len(sim.state["robots"])<=3 else 2)
