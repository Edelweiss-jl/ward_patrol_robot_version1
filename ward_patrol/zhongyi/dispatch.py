"""Dispatch scoring from Zhongyi for ward inspection tasks."""
from collections import defaultdict

from ward_patrol.maps.geometry import footprint
from .pathfinding import RADIUS, OBSTACLE_RADIUS, ride_steps, sweep_hits_point
from . import robot_capacity as capacity

RESERVE = 12
STEP_ENERGY = .25
LIFT_ENERGY = .5
PICK_ENERGY = .5
INSPECTION_ENERGY = .75
STATION_TYPES = {"receiving": "收货区", "staging": "暂存区", "dispatch": "发货区"}


def job_points(nav, job):
    return {point: job["destination"] for point in nav.points(job["destination"])}


def pending_jobs(conn, model_id, limit=-1):
    # 先处理优先级数字大的任务。两个任务优先级相同时，
    # 先处理编号小的那个，让每次排队的顺序都一致。
    return conn.execute(
        """SELECT * FROM robot_jobs WHERE warehouse_id=? AND status='queued'
           ORDER BY priority DESC, id LIMIT ?""", (model_id, limit),
    ).fetchall()


def radius(robot):
    return footprint(robot["model"]) if robot.get("model") else RADIUS


def blockers(state, robot):
    positions = {tuple(p): OBSTACLE_RADIUS for p in state.get("pedestrians", {}).values()}
    for lift in state["lifts"].values():
        if lift.get("passenger"):
            positions[tuple(lift["exit"])] = OBSTACLE_RADIUS
    for other in state["robots"]:
        if other["id"] == robot["id"]:
            continue
        if other["lift"]:
            lift = state["lifts"][other["lift"]["id"]]
            if not lift["remaining"] or robot["id"] in lift["riders"]:
                continue
            point = tuple(lift["exit"])
        else:
            point = tuple(other["point"])
        positions[point] = max(positions.get(point, 0), radius(other))
    return positions


def parked_clear(point, positions, size=RADIUS):
    return not any(point[0] == other[0] and sweep_hits_point(
        point, point, other, size + (positions[other] if isinstance(positions, dict) else RADIUS))
        for other in positions)


def lift_waits(state, nav):
    waits = {}
    for key, lift in state["lifts"].items():
        for floor, _, _ in nav.landings[key]:
            position = lift["exit"][0] if lift["owner"] else lift["floor"]
            known = lift["remaining"] + 4 * abs(position - floor) + 8 * len(lift["queue"])
            samples = sorted(lift["samples"].get(str(floor), []))
            reference = samples[(9*len(samples)-1)//10] if len(samples) >= 5 else 3
            waits[key, floor] = max(known, reference)
    return waits


def route(nav, state, start, points, traffic=(), weight=0):
    return nav.route(tuple(start), points, tuple(map(tuple, state["blocks"])), traffic,
                     lift_waits(state, nav), tuple(key for key, lift in state["lifts"].items()
                                                  if lift["offline"] or weight > capacity.lift_limit(nav.lifts[key])))


def endpoint(start, path):
    return tuple(path[-1][0]) if path else tuple(start)


def movement_energy(path):
    return sum(LIFT_ENERGY if lift else STEP_ENERGY for _, lift in path)


def robot_type(job):
    return "monitor" if job["kind"] == "inspection" else "handling"


def bid(nav, state, robot, job, goals, traffic=(), *, failures=None):
    def reject(message):
        if failures is not None:
            failures.append(message)
        return None
    if robot.get("type", robot_type(job)) != robot_type(job):
        return reject("车型不匹配")
    # 先看车上已有货物和这单货物加起来有多重。
    # 如果是处方任务，还要看这单货物是否超过一个车载槽能装的重量。
    limits = capacity.profile(robot)
    load = job.get("load_mg", 0)
    carried = job.get("carried_mg", 0)
    if (load is None or carried is None or carried + load > limits["payload_kg"] * capacity.MG_PER_KG
            or job.get("prescription") and load > limits["slot_kg"] * capacity.MG_PER_KG):
        return reject("超过车辆载重限制")
    loaded = capacity.total_weight(robot, carried + load)
    picking_weight = carried + (job.get("picked_mg") or 0)
    # 机器人去取货时和取到货之后，车加货的总重可能不同。
    # 规划每段路线时用当时的重量，超过电梯限重的路线不能选。
    first_weight = capacity.total_weight(robot, picking_weight) if job["phase"] in {"pickup", "pick"} else loaded
    first = route(nav, state, robot["point"], goals, traffic, first_weight)
    if first is None:
        return reject("去程不可达，请检查通道或电梯通行条件")
    cost, path = first
    station = endpoint(robot["point"], path)
    # 先算当前这段路线会消耗多少电，再根据任务类型加上巡检或取货本身的耗电。
    finish, total, energy = station, cost, movement_energy(path)
    if job["kind"] == "inspection":
        energy += INSPECTION_ENERGY
    elif job["phase"] in {"pick", "pickup"}:
        energy += PICK_ENERGY * max(1, len(job.get("remaining_stations", [])) - 1)
    onward_stations = job.get("remaining_stations", [])[1:] if isinstance(job, dict) else []
    if job["phase"] == "pickup":
        onward_stations = [job["destination"]]
    stage_weights = job.get("stage_weights", [])
    # 如果取货之后还要去送货，或者还有其他作业点，就一段一段往下算。
    # 每段的路线代价加到 total，移动耗电加到 energy。
    # 返回的 path 是车接下来马上要走的那一段。
    for index, key in enumerate(onward_stations):
        weight = loaded
        if index < len(stage_weights):
            picking_weight += stage_weights[index]
            weight = capacity.total_weight(robot, picking_weight)
        second = route(nav, state, finish, nav.points(key), traffic if job["phase"] == "pickup" else (), weight)
        if second is None:
            return reject("后续作业点不可达")
        seconds, onward = second
        finish = endpoint(finish, onward)
        total += seconds
        energy += movement_energy(onward)
    # 做完任务之后，车还得能回到自己的停车点。
    # 如果找不到返停路线，这辆车就不能接这项任务。
    home = route(nav, state, finish, (tuple(robot["home"]),), weight=capacity.total_weight(robot))
    if home is None:
        return reject("返停路线不可达")
    # 最低电量 = 完成任务需要的电 + 返回停车点需要的电 + 到站后要保留的电。
    # cost 只记录去各作业点的路线代价，用来比较合格车辆，返停路线用于检查和算电量。
    required = round(energy + movement_energy(home[1]) + robot.get("safety_battery", RESERVE), 2)
    return {"cost": total, "path": path, "finish": finish, "target": goals[station], "required": required,
            "energy": energy}


def projected_queue(nav, state, jobs, active):
    """Estimate next work from running endpoints. Actual dispatch repeats every check."""
    available = []
    for robot in state["robots"]:
        if robot["blocked"] or robot.get("custody_order") or (robot["lift"] and state["lifts"][robot["lift"]["id"]]["offline"]):
            continue
        point = robot["lift"]["exit"] if robot["lift"] else robot["point"]
        remaining = state["lifts"][robot["lift"]["id"]]["remaining"] if robot["lift"] else 0
        energy = movement_energy(robot["path"])
        for destination, lift in robot["path"]:
            remaining += ride_steps(point, destination) if lift else 1
            point = destination
        current = active.get(robot["job"])
        if current and current["phase"] in {"pick", "pick_wait", "pick_hold"}:
            # A manual confirmation has no predictable completion time.
            continue
        if current and current["phase"] == "pickup" and current["status"] == "running":
            onward = route(nav, state, point, nav.points(current["destination"]))
            if not onward:
                continue
            remaining += onward[0]
            energy += movement_energy(onward[1])
            point = endpoint(point, onward[1])
        available.append(({**robot, "point": point, "battery": max(0, robot["battery"]-energy)}, remaining))
    result = []
    for job in jobs:
        options = []
        for index, (robot, ready) in enumerate(available):
            if job.get("requested_robot") not in (None,robot["id"]):
                continue
            profile = nav.for_robot(robot)
            offer = bid(profile, state, robot, job, job_points(profile, job))
            if offer and offer["required"] <= robot["battery"]:
                options.append((ready + offer["cost"], robot["id"], index, offer))
        if not options:
            continue
        finish, robot_id, index, offer = min(options)
        robot, _ = available[index]
        available[index] = ({**robot, "point": offer["finish"], "battery": robot["battery"]-offer["energy"]}, finish)
        result.append({"id": job["id"], "robot": robot_id, "eta": finish, "target": offer["target"]})
    return result

