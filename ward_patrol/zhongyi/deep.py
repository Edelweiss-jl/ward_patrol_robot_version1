"""Masked actor inference shared by native simulation and offline rollouts."""
import json
import math
from pathlib import Path

from . import dispatch, batch_policy
from .lidar import RangeSensor, body
from .pathfinding import coordinates, STEP

ROOT = Path(__file__).resolve().parents[2] / "models" / "dispatch"
HEADS = ("dispatch", "local", "team")
DIM = 18
HIDDEN = 24


def load_model(path=ROOT / "actors.json"):
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        if data["version"] not in (1, 2) or not isinstance(data.get("report"), dict):
            return None
        report = data["report"]
        if "batch" in data:
            weights = data["batch"]
            if (len(weights)!=len(batch_policy.ACTIONS)
                    or not all(len(row)==batch_policy.DIM and all(math.isfinite(v) for v in row)
                               for row in weights)):
                return None
        if (not isinstance(report["history"], list) or not report["history"]
                or type(report["evaluation_seed"]) is not int
                or not all(report["comparison"][name] for name in ("baseline", *HEADS, "combined"))):
            return None
        for key in HEADS:
            a, b, c = data[key]
            if len(a) != HIDDEN or len(b) != HIDDEN or len(c) != HIDDEN:
                return None
            if not all(len(row) == DIM for row in a):
                return None
            if not all(math.isfinite(x) and abs(x) < 100 for row in [*a, b, c] for x in row):
                return None
        return data
    except (KeyError, ValueError, TypeError, OSError, OverflowError):
        return None


ORIGINAL = load_model()
TRAFFIC = load_model(ROOT / "traffic" / "actors.json")
MODEL = load_model(ROOT / "paired" / "actors.json") or TRAFFIC or ORIGINAL


def score(weights, row):
    a, b, c = weights
    return sum(v * math.tanh(bias + sum(w*x for w, x in zip(unit, row)))
               for v, bias, unit in zip(c, b, a))


class Controller:
    def __init__(self, model, heads=HEADS, sampler=None):
        self.model, self.heads, self.sampler = model, heads, sampler
        self.batch_weights = model.get("batch") if model and set(heads)==set(HEADS) else None
        self.traffic_policy = bool(model and model.get("version") == 2)

    def act(self, sim, head, rows, mask, labels, robot=None):
        rows = [r + [0.]*(DIM-len(r)) for r in rows]
        if self.sampler:
            choice = self.sampler(sim, head, rows, mask, robot)
        else:
            choice = max((i for i, ok in enumerate(mask) if ok),
                         key=lambda i: score(self.model[head], rows[i]))
        info = sim.state.setdefault("deep_stats", {}).setdefault(head, {"count": 0})
        info.update(count=info["count"]+1, last=labels[choice])
        if robot:
            robot["decision"] = dict(tick=sim.state["tick"], head=head, label=labels[choice])
        return choice

    def bid(self, sim, job, options, following):
        # Include the entire fleet in the categorical distribution. Invalid bids have zero probability.
        offers = {o[1]: o for o in options}
        cars = sim.state["robots"]
        floors = [sim.nav.objects[t["destination"]]["floor"] for t in following]
        rows, mask = [], []
        for r in cars:
            bid = offers.get(r["id"])
            mask.append(bool(bid))
            if not bid:
                rows.append([])
                continue
            cost, _, _, offer = bid
            floor = r["point"][0]
            target = offer["finish"][0]
            rows.append([cost/80, offer["energy"]/30, r["battery"]/100, offer["required"]/100,
                         float(floor == target), abs(floor-target)/4, floors.count(floor)/2,
                         floors.count(target)/2, job["priority"]/3, floor/5, target/5,
                         sum(len(l["queue"]) for l in sim.state["lifts"].values())/4,
                         cost*job["priority"]/240])
        i = self.act(sim, "dispatch", rows, mask, ["派车 "+r["id"] for r in cars])
        return offers[cars[i]["id"]]

    def hold_inbound(self, sim, job, options):
        """Keep a pair working the remote floor rather than flooding a single lift."""
        if (not self.traffic_policy or "team" not in self.heads or job.get("requested_robot")
                or len(sim.state["lifts"]) != 1 or len(sim.state["robots"]) < 4):
            return False
        floor = options[0][3]["finish"][0]
        if any(o[2]["point"][0] == floor for o in options):
            return False
        # Blocked jobs do not consume this soft quota. The active jobs are
        # reread because earlier assignments in this tick also count.
        return sum(1 for j in sim.jobs().values() if j["status"] == "running"
                   and sim.nav.objects[j["destination"]]["floor"] == floor) >= 2

    def coordinate(self, sim, jobs):
        state = sim.state
        if "team" not in self.heads or state["tick"] % (2 if self.traffic_policy else 4):
            return
        cars = {r["id"]: r for r in state["robots"]}
        def vote(r, queued):
            job = jobs.get(r["job"])
            obs = [r["battery"]/100, min(1, r["wait"]/12), len(r["path"])/80,
                   (job["priority"] if job else 0)/3, float(queued), r["point"][0]/5]
            if self.traffic_policy:
                obs += [sum(len(l["queue"]) for l in state["lifts"].values())/len(cars),
                        sum(p[0]==r["point"][0] for p in state.get("pedestrians", {}).values())/4]
            return self.act(sim, "team", [[0]+obs, [1]+obs], [True, True],
                            ["让行", "申请通行"], r)
        for lift in state["lifts"].values():
            q = lift["queue"]
            # Never displace a car already approaching the cabin, or starve older requests.
            if len(q) >= 2 and lift["owner"] and not lift["boarding"] and state["tick"]-q[0]["tick"] < 12:
                if all(cars[item["robot"]]["status"] == "候梯" for item in q):
                    q[:] = sorted(q, key=lambda item: -vote(cars[item["robot"]], True))
        seen = set()
        for r in cars.values():
            if (self.traffic_policy and r["job"] and r["wait"] >= 8 and state["tick"] % 4 == 0
                    and not r["lift"] and not r.get("yield_until") and not r["blocked"]):
                self.clear_return_lane(sim, r, cars.values())
            if (not r["job"] or not r["path"] or r["lift"] or r.get("exiting")
                    or r["path"][0][1] or r["id"] in seen or r["wait"] >= 8):
                continue
            peer = sim.conflict(r, tuple(r["path"][0][0]))
            if (not peer or not peer["job"] or not peer["path"] or peer.get("exiting")
                    or peer["id"] in seen or peer["path"][0][1]):
                continue
            seen.update([r["id"], peer["id"]])
            a, b = vote(r, False), vote(peer, False)
            if a != b:
                loser, winner = (r, peer) if b else (peer, r)
                if not loser.get("yield_until") and loser["wait"] >= 2:
                    sim.pull_aside(loser, winner)

    @staticmethod
    def clear_return_lane(sim, robot, cars):
        # A bed-side car may be several cells away behind a single exit. Test
        # whether removing just this waiting car makes its return feasible.
        for peer in cars:
            if (peer["status"] != "等待返停" or peer["job"] or peer["lift"] or peer.get("dock")
                    or peer["point"][0] != robot["point"][0] or peer["path"]):
                continue
            nav = sim.nav.for_robot(peer)
            traffic = dispatch.blockers(sim.state, peer)
            goal = (tuple(peer["home"]),)
            if dispatch.route(nav, sim.state, peer["point"], goal, traffic):
                continue
            traffic.pop(tuple(robot["point"]), None)
            solution = dispatch.route(nav, sim.state, peer["point"], goal, traffic)
            if solution and sim.pull_aside(robot, dict(peer, path=solution[1]), full_lane=True):
                return True
        return False

    def local(self, sim, r, job, nav, traffic):
        # One discrete velocity or heading decision per four ticks near a moving object.
        if ("local" not in self.heads or not job or r.get("exiting") or r.get("yield_until")
                or sim.state["tick"] < r.get("next_local", 0) or r["path"][0][1]):
            return False
        here = tuple(r["point"])
        ahead = tuple(r["path"][0][0])
        dx, dy = ahead[1]-here[1], ahead[2]-here[2]
        blocks = tuple(map(tuple, sim.state["blocks"]))
        nearby = [(p, radius) for p, radius in [*traffic.items(), *((p, .3) for p in blocks)]
                  if p[0] == here[0] and math.dist(here, p)*STEP <= 2.5
                  and (p[1]-here[1])*dx+(p[2]-here[2])*dy >= 0]
        if not nearby:
            return False
        if self.traffic_policy and nav.passable(here, ahead, blocks, traffic):
            return False
        r["next_local"] = sim.state["tick"] + 4
        sensor = RangeSensor(r["id"], dict(fov=180, rays=9, range=3., dropout=0., noise=0.))
        sensor.point, sensor.yaw = here, math.atan2(dy, dx)
        shapes = [("wall", o) for o in nav.solids[here[0]]]
        shapes += [("mobile", body(str(i), p, 2*size, 2*size)) for i, (p, size) in enumerate(nearby)]
        rays = [math.dist(coordinates(here), end)/3 for end, _ in sensor.beams(shapes)]
        left, right = [(here[0], here[1]-s*dy, here[2]+s*dx) for s in (-1, 1)]
        free = [nav.passable(here, p, blocks, traffic) for p in (ahead, left, right)]
        obs = rays + [min(1, r["wait"]/12), len(r["path"])/80, nav.radius, r["battery"]/100]
        rows = [obs + [float(i == j) for j in range(5)] for i in range(5)]
        action = self.act(sim, "local", rows, [free[0], True, free[1], free[2], True],
                          ["正常前进", "减速等待", "向左绕行", "向右绕行", "重规划"], r)
        if action == 1:
            r.update(status="交通等待", check_route=True)
            return True
        if action >= 2:
            via = (left, right)[action-2] if action < 4 else None
            return sim.replan(r, job, traffic, reason="雷达避障", via=via)
        return False
