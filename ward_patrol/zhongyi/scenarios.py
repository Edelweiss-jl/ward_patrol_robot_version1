"""Seeded native-engine episodes. No workbench storage, MQTT or patient records."""
from copy import deepcopy
from random import Random
from itertools import combinations
import json

from ward_patrol.maps.geometry import DEFAULT_MODELS
from ward_patrol.maps.templates import _shaft_demo, _object, modeling_showcase
from ward_patrol.zhongyi import deep, dispatch
from ward_patrol.zhongyi.ward import WardEngine
from ward_patrol.zhongyi.pathfinding import OBSTACLE_RADIUS


SUITES = ("mixed", "maze", "rush", "crossing")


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


class RulesOnly(deep.Controller):
    def coordinate(self, sim, jobs):
        if sim.state["tick"] % 4:
            return
        for robot in sim.state["robots"]:
            if (robot["job"] and robot["wait"] >= 8 and not robot["lift"]
                    and not robot.get("yield_until") and not robot["blocked"]):
                self.clear_return_lane(sim, robot, sim.state["robots"])


def scenario(seed, suite="original"):
    rng = Random(seed)
    doc = setup()
    doc["name"] = f"训练病区 · {seed}"
    doc["floors"] = doc["floors"][:rng.choice((3, 4)) if suite == "original" else 4]
    _shaft_demo(doc)
    for level, floor in enumerate(doc["floors"], 1):
        floor["name"] = f"{level} 层"
        for obj in floor["objects"]:
            if obj["kind"] == "door":
                obj["x"] += rng.choice((-.5, 0., .5))
                obj["width"] = rng.choice((2., 2.2, 2.4))
            elif obj["kind"] == "parking":
                obj["y"] = rng.choice((-2., -2.5, -3.))
        if suite in ("maze", "mixed"):
            # Staggered partitions create alternating approaches and passing pockets.
            for j, (x, y) in enumerate(((.1, -.8), (2.3, -3.8), (5.6, -.8))):
                _object(floor, "wall", f"F{level}-wing-{j}", "分流隔墙", x+rng.choice((-.25,.25)),
                        y, rng.choice((1.2,1.5)), .16, rotation=90)
    cars = [dict(id=f"R{i}", floor_id=f"F{i}", parking_id=f"F{i}-parking", model_id="small")
            for i in range(1, 4)]
    services = sorted(o["id"] for f in doc["floors"] for o in f["objects"] if o["kind"] == "service")
    tasks = [(bed, rng.randint(1, 3), rng.randint(2, 8)) for bed in rng.sample(services, 6)]
    if suite in ("rush", "mixed"):
        for i in range(1, 3 if suite == "rush" else 2):
            parking = f"F{i}-east-park"
            _object(doc["floors"][i-1], "parking", parking, "东侧停车位", 6, -2.5, .6, .6)
            cars.append(dict(id=f"R{3+i}", floor_id=f"F{i}", parking_id=parking, model_id="small"))
        top = [b for b in services if b.startswith("F4-")]
        rng.shuffle(top)
        rest = rng.sample([b for b in services if b not in top], 2)
        tasks = [(b, 3 if b in top else rng.randint(1,2), rng.randint(3,8)) for b in top+rest]
    return doc, cars, tasks, rng.randint(1, 3), rng.randrange(8)


def pedestrians(sim, offset, suite):
    state = sim.state
    tick = state["tick"]
    nav = sim.nav.for_robot(state["robots"][0])
    people = state.setdefault("pedestrians", {})
    occupied = {tuple(r["lift"]["exit"] if r["lift"] else r["point"]):dispatch.radius(r)
                for r in state["robots"]}
    # Native grid coordinates. The first group crosses the lift access corridor.
    for i, (level, x, y, dx, dy) in enumerate([
        (1, 3, 6, 0, .5), (4, 7.5, 7, .5, 0), (2, 3, 8.5, 0, -.5),
        (4, 10.5, 6, 0, .5), (3, 5, 6, .5, 0)
    ][:4 if suite == "mixed" else 5]):
        key = f"person-{i+1}"
        start = (offset+3*i)%10 + (18 if level==4 else 0)
        age = tick-start
        if age < 0:
            continue
        if age >= 84:
            if key in people:
                del people[key]
            continue
        interval = 2 + (i+offset)%2
        if age % interval:
            continue
        phase = (age//interval)%10
        steps = min(phase,10-phase)
        target = nav.nearby(level, x+steps*dx, y+steps*dy, 0)[0]
        here = people.get(key, target)
        target = (level, *(p+max(-1,min(1,q-p)) for p,q in zip(here[1:],target[1:])))
        traffic = {**occupied, **{p:OBSTACLE_RADIUS for k,p in people.items() if k!=key}}
        if target != people.get(key) and nav.passable(here,target,(),traffic):
            people[key] = target


def move_cart(sim, floor, offset):
    """Move along the aisle, stopping for walls, vehicles and lift exits."""
    state = sim.state
    tick = state["tick"]
    if tick >= 60:
        if state["blocks"]:
            state.update(blocks=[], carts={})
            sim.refresh_obstacles()
        return
    if tick % 3:
        return
    nav = sim.nav.for_robot(state["robots"][0])
    current = state["blocks"][0] if state["blocks"] else None
    k = abs((tick//3 + offset) % 16 - 8)
    target = nav.nearby(floor, 5.5 + .5*k, 7., 0)[0]
    if current:
        delta = max(-1, min(1, target[1]-current[1]))
        target = (floor, current[1]+delta, current[2])
    occupied = {tuple(r["lift"]["exit"] if r["lift"] else r["point"]): dispatch.radius(r)
                for r in state["robots"]}
    if (target == current or not nav.passable(current or target, target, (), occupied)
            or not dispatch.parked_clear(target, occupied, OBSTACLE_RADIUS)):
        return
    state.update(blocks=[target], carts={"training-cart":target})
    sim.refresh_obstacles()


def episode(seed, controller=None, capture=None, horizon=320, runtime=None, suite="original"):
    doc, cars, tasks, floor, offset = scenario(seed, suite)
    engine = runtime.engine if runtime else WardEngine(doc, ":memory:")
    try:
        model = next(m for m in DEFAULT_MODELS if m["id"] == "small")
        if not runtime:
            for car in cars:
                engine.create_robot(car["floor_id"], car["parking_id"], model=model)
        for i, (bed, priority, dwell) in enumerate(tasks):
            engine.queue(str(i), bed, priority=priority, dwell_ticks=dwell)
        sim = engine._load()
        engine.simulation = sim
        sim.controller = controller
        state = sim.state
        done = waits = blocked = cursor = 0
        energy = 0
        rewards = []
        for _ in range(horizon):
            if suite in ("mixed", "crossing"):
                pedestrians(sim, offset, suite)
            elif suite == "original":
                move_cart(sim, floor, offset)
            sim.advance()
            active = [r for r in state["robots"] if not r["lift"]]
            for a, b in combinations(active, 2):
                if not dispatch.parked_clear(a["point"], {tuple(b["point"]):dispatch.radius(b)}, dispatch.radius(a)):
                    raise RuntimeError(f"Robot overlap at seed {seed}, tick {state['tick']}")
            dynamic = {p:OBSTACLE_RADIUS for p in [*state["blocks"], *state.get("pedestrians", {}).values()]}
            if any(not dispatch.parked_clear(r["point"], dynamic, dispatch.radius(r))
                   for r in active):
                raise RuntimeError(f"Dynamic obstacle overlap at seed {seed}, tick {state['tick']}")
            waiting = sum(r["status"] in ("交通等待", "候梯", "让行等待") for r in active)
            waits += waiting
            used = sum(100-r["battery"] for r in state["robots"])
            reward = -.01*(len(tasks)-done) - .015*waiting - .02*(used-energy)
            energy = used
            for row in engine.conn.execute("SELECT id,kind,job_id FROM robot_events WHERE id>? ORDER BY id", (cursor,)):
                cursor = row["id"]
                if row["kind"] == "完成":
                    done += 1
                    reward += 3 + tasks[row["job_id"]-1][1]*(1-state["tick"]/horizon)
                elif row["kind"] == "受阻":
                    blocked += 1
                    reward -= 3
            rewards.append(reward)
            if capture:
                capture(doc, cars, sim, tasks)
            if done == len(tasks):
                break
        rewards[-1] -= 4*(len(tasks)-done)
        return dict(completed=done, ticks=state["tick"], blocked=blocked, waits=waits,
                    energy=energy, reward=round(sum(rewards), 4),
                    decisions=deepcopy(state.get("deep_stats", {}))), rewards
    finally:
        if not runtime:
            engine.close()
