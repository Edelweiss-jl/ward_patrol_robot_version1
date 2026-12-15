"""Live-only traffic. Persist routes and random streams with the native run."""
import math
from random import Random
from secrets import randbits

from . import dispatch, robot_capacity
from .pathfinding import OBSTACLE_RADIUS, ride_steps

PERSON = dict(id="__pedestrian__", width=.48, length=.36, appearance={"height":1.7})
WEIGHT = 70


def occupancy(state, skip=None):
    traffic = {tuple(p): OBSTACLE_RADIUS for key,p in state.get("pedestrians",{}).items() if key!=skip}
    for r in state["robots"]:
        point = tuple(r["lift"]["exit"] if r["lift"] else r["point"])
        traffic[point] = max(traffic.get(point,0), dispatch.radius(r))
    for lift in state["lifts"].values():
        if lift.get("passenger") and lift["passenger"]!=skip:
            traffic[tuple(lift["exit"])] = OBSTACLE_RADIUS
    return traffic


def random_cell(nav, levels, rng, blocks, traffic):
    levels = list(levels)
    rng.shuffle(levels)
    for level in levels:
        w,h = nav.floors[level]
        for _ in range(48):
            p = nav.nearby(level,rng.random()*w,rng.random()*h,0)[0]
            if nav.passable(p,p,blocks,traffic):
                return p
    raise ValueError("没有找到空闲位置，请更换楼层或移除一些障碍。")


def release(lift):
    lift.pop("passenger",None)
    lift.update(owner=None,entry=None,exit=None,remaining=0,boarding=0)


def edit(sim, kind, level=None, identity=None, location=None, seed=None):
    state = sim.state
    walkers = state.setdefault("walkers",{})
    people = state.setdefault("pedestrians",{})
    carts = state.setdefault("carts",{})
    nav = sim.nav.for_robot({"model":PERSON})
    refresh = kind=="cart" or (kind=="remove" and identity in carts)
    if kind=="remove":
        if identity not in walkers and identity not in carts:
            raise ValueError("找不到该行人或障碍物")
        for lift in state["lifts"].values():
            if lift.get("passenger")==identity:
                # Finish the empty journey if the passenger was removed mid-ride.
                destination,remaining = lift["exit"][0],lift["remaining"]
                release(lift)
                lift.update(calling=destination,remaining=remaining)
        walkers.pop(identity,None)
        people.pop(identity,None)
        carts.pop(identity,None)
    else:
        if kind not in ("cart","person") or level is not None and level not in nav.floors:
            raise ValueError("无效的投放类型或楼层")
        if not identity:
            serial = state.get("scene_serial",0)
            while True:
                serial += 1
                identity = ("行人" if kind=="person" else "障碍")+str(serial)
                if identity not in carts and identity not in walkers:
                    break
            state["scene_serial"] = serial
        if identity in walkers or kind=="person" and identity in carts:
            raise ValueError("编号已存在，请先移除或换一个编号")
        if identity not in carts and len(carts)+len(walkers)>=32:
            raise ValueError("场景内最多同时保留 32 个行人和障碍物")
        rng = Random(randbits(64) if seed is None else seed)
        blocks = [tuple(p) for k,p in carts.items() if k!=identity]
        traffic = occupancy(state)
        if location is None:
            for r in state["robots"]:
                traffic[tuple(r["home"])] = 1.
            for p in nav.links:
                traffic[p] = 1.
            for key in nav.chargers:
                for p in nav.points(key):
                    traffic[p] = 1.
            point = random_cell(nav,[level] if level else nav.floors,rng,blocks,traffic)
        else:
            if not all(type(v) in (int,float) and math.isfinite(v) for v in location):
                raise ValueError("坐标无效")
            point = nav.nearby(level,*location,1)[0]
            if not nav.passable(point,point,blocks,traffic):
                raise ValueError("位置越界或与车辆、人员或障碍物重叠")
        if kind=="cart":
            carts[identity] = point
        else:
            people[identity] = point
            walkers[identity] = dict(seed=rng.getrandbits(64),path=[],next=0,status="准备出发",trips=0)
    state["blocks"] = list(carts.values())
    if refresh:
        sim.refresh_obstacles()
    return identity


def new_route(sim, nav, walker, here, traffic, blocks):
    rng = Random(walker["seed"])
    walker["seed"] = rng.getrandbits(64)
    state = sim.state
    offline = [k for k,l in state["lifts"].items()
               if l["offline"] or robot_capacity.lift_limit(nav.lifts[k])<WEIGHT]
    others = [f for f in nav.floors if f!=here[0]]
    cross = (not walker.pop("yield_landing",False) and others and len(offline)<len(nav.lifts)
             and (not walker["trips"] or rng.random()<.55))
    for attempt in range(8):
        try:
            goal = random_cell(nav,others if cross and attempt<5 else [here[0]],rng,blocks,traffic)
        except ValueError:
            continue
        if goal==here or goal in nav.links:
            continue
        route = nav.route(here,[goal],blocks,traffic,dispatch.lift_waits(state,nav),offline)
        if route and route[1]:
            walker.update(path=route[1],target=goal[0],status="行走",interval=rng.choice([1,2,2,3]),
                          rest=rng.randint(2,12),stuck=0)
            return True
    walker.update(status="等待通行",next=state["tick"]+8,target=None)
    return False


def advance(sim):
    state = sim.state
    nav = sim.nav.for_robot({"model":PERSON})
    people = state["pedestrians"]
    tick = state["tick"]
    blocks = tuple(map(tuple,state["blocks"]))
    for key,w in state["walkers"].items():
        traffic = occupancy(state,key)
        if w.get("lift"):
            lift = state["lifts"][w["lift"]]
            exit_point = tuple(lift["exit"])
            if not lift["remaining"] and not lift["offline"] and nav.passable(exit_point,exit_point,blocks,traffic):
                people[key] = exit_point
                release(lift)
                w.update(lift=None,status="已出梯",next=tick+1)
                sim.event("行人出梯",f"{key} · {exit_point[0]}F")
            continue
        if tick<w["next"]:
            continue
        here = tuple(people[key])
        if not w["path"] and not new_route(sim,nav,w,here,traffic,blocks):
            continue
        dest,lift_id = w["path"][0]
        dest = tuple(dest)
        w["next"] = tick+w["interval"]
        if lift_id:
            lift = state["lifts"][lift_id]
            w["status"]="候梯"
            if (lift["offline"] or lift["owner"] or lift["queue"] or lift["remaining"]
                    or not nav.passable(dest,dest,blocks,traffic)):
                w["stuck"] += 1
                if lift["queue"] or lift["offline"] or w["stuck"]>=6:
                    w.update(path=[],target=None,status="让行",yield_landing=True)
                continue
            if lift["floor"]!=here[0]:
                lift.update(calling=here[0],remaining=4*abs(here[0]-lift["floor"]))
                w["next"]=tick+lift["remaining"]
                continue
            lift.update(owner=key,passenger=key,entry=here,exit=dest,remaining=ride_steps(here,dest))
            del people[key]
            w.update(lift=lift_id,status="乘梯中")
            sim.event("行人进梯",f"{key} · {here[0]}F → {dest[0]}F")
        else:
            if not nav.passable(here,dest,blocks,traffic):
                w["stuck"]+=1
                w["status"]="让行"
                if w["stuck"]>=3:
                    w.update(path=[],target=None)
                continue
            people[key] = dest
            w.update(status="行走",heading=math.degrees(math.atan2(dest[2]-here[2],dest[1]-here[1])),stuck=0)
        w["path"].pop(0)
        if not w["path"] and not lift_id:
            w.update(next=tick+w["rest"],status="停留",trips=w["trips"]+1,target=None)
