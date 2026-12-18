"""Zhongyi discrete simulation adapted to bedside inspection jobs.

Dispatch, battery bidding, route rechecks, movement and elevator arbitration
come from zhongyi/services/simulation.py and dispatch.py.
"""
import json
import time

from .incremental import repair
from . import charging, learning, deep, batch_policy, visitors
from . import dispatch, pathfinding as paths, robot_capacity as capacity

ROBOT_TYPES = {"monitor": {"name": "巡检机器人"}}
DEFAULT_FLEET = {"monitor": 1}

def make_robot(serial, kind, home, parking_id=None, battery=100, safety=dispatch.RESERVE):
    return {"id": f"AMR-{serial:02d}", "type": kind, "home": home, "point": home,
            "battery": battery, "initial_battery": battery, "safety_battery": safety, "parking_id": parking_id,
            "job": None, "path": [],
            "lift": None, "wait": 0, "blocked": False, "status": "待命"}


def initial_state(nav, revision, counts=None):
    counts = dict(DEFAULT_FLEET if counts is None else counts)
    types = [kind for index in range(max(counts.values())) for kind in ROBOT_TYPES if index < counts[kind]]
    robots = []
    occupied = []
    portals = [point for points in nav.landings.values() for point in points]

    def add(home, parking_id=None):
        occupied.append(home)
        robots.append(make_robot(len(robots)+1, types[len(robots)], home, parking_id))

    parking = sorted((obj for obj in nav.objects.values() if obj["kind"] == "parking" and not obj.get("charger")),
                     key=lambda obj: (obj.get("floor", 1), obj["id"]))
    loading_points = tuple(point for obj in nav.objects.values()
                           if obj["kind"] == "area" and obj["area_type"] in dispatch.STATION_TYPES
                           for point in nav.points(obj["id"]))
    loading_access = {obj["id"]: bool(nav.route(points[0], loading_points))
                      for obj in parking if types and loading_points and (points := nav.points(obj["id"]))}
    # Start on distinct floors when a parking bay is available on each.
    covered = set()
    while parking and len(robots) < len(types):
        parking.sort(key=lambda obj: obj.get("floor", 1) in covered)
        if types[len(robots)] == "handling" and loading_points:
            parking.sort(key=lambda obj: not loading_access.get(obj["id"]))
        obj = parking.pop(0)
        for point in nav.points(obj["id"]):
            if dispatch.parked_clear(point, occupied + portals):
                add(point, obj["id"])
                covered.add(point[0])
                break
    for level, (length, width, *_) in nav.floors.items():
        for x, y in ((1, 1), (length-1, width-1), (length-1, 1), (1, width-1)):
            for point in paths.nearby(level, x, y, 5):
                if len(robots) == len(types):
                    break
                if nav.static_clear(point, point) and dispatch.parked_clear(point, occupied + portals):
                    add(point)
    lifts = {key: {"floor": min(lift["stops"]), "owner": None, "remaining": 0, "entry": None,
                   "exit": None, "riders": {}, "boarding": 0, "queue": [], "offline": False, "samples": {}}
             for key, lift in nav.lifts.items()}
    return {"robots": robots, "fleet_counts": counts, "lifts": lifts, "blocks": [], "revision": revision,
            "enabled": False, "last_tick": 0, "tick": 0, "preview": [], "preview_due": 0}


class Simulation:
    def __init__(self, conn, model_id, nav, revision, state):
        self.conn, self.id, self.nav = conn, model_id, nav
        self.revision, self.state = revision, state
        self.controller = deep.Controller(deep.MODEL, state["deep"]) if state.get("deep") and deep.MODEL else None

    def save(self):
        self.conn.execute(
            """INSERT INTO robot_runs VALUES (?, ?) ON CONFLICT(warehouse_id) DO UPDATE SET state=excluded.state""",
            (self.id, json.dumps(self.state, ensure_ascii=False)),
        )

    def parking_sites(self, model=None):
        nav = self.nav.for_robot({"model":model})
        robots = self.state["robots"]
        reserved = {robot["parking_id"]: robot["id"] for robot in robots if robot.get("parking_id")}
        occupied = {point: nav.radius for points in nav.landings.values() for point in points}
        for robot in robots:
            for key in ("home", "point"):
                point = tuple(robot[key])
                occupied[point] = max(occupied.get(point,0),dispatch.radius(robot))
        blocks = tuple(map(tuple, self.state["blocks"]))
        sites = []
        numbers = {}
        bays = sorted((obj for obj in self.nav.objects.values() if obj["kind"] == "parking" and not obj.get("charger")),
                      key=lambda obj: (obj.get("floor", 1), obj["y"], obj["x"], obj["id"]))
        for bay in bays:
            level = bay.get("floor", 1)
            numbers[level] = numbers.get(level, 0) + 1
            owner = reserved.get(bay["id"])
            point = next((point for point in nav.points(bay["id"]) if not owner
                          and dispatch.parked_clear(point, occupied, nav.radius) and nav.passable(point, point, blocks)), None)
            reason = f"已分配给 {owner}" if owner else "可用" if point else "车位受阻或空间不足"
            sites.append({"id": bay["id"], "floor": level, "label": f"车位 {numbers[level]:02d}",
                          "point": point, "reason": reason})
        return sites

    def create_robot(self, kind, battery, safety, initial_floor, parking_id, model=None, parking_charge_percent=50):
        if type(parking_charge_percent) not in (float,int) or not 0 <= parking_charge_percent <= 100:
            raise ValueError("停车充电阈值须在 0 至 100% 之间")
        if kind not in ROBOT_TYPES:
            raise ValueError("请选择取货机器人或监测机器人。")
        if battery is None or not 0 <= battery <= 100 or safety is None or not 0 <= safety < 100:
            raise ValueError("初始电量须为 0–100%，安全电量须为 0–99%。")
        if initial_floor not in self.nav.floors:
            raise ValueError("请选择初始楼层。")
        if self.state["revision"] != self.revision:
            raise ValueError("地图版本已变更，请重新准备巡查。")
        site = next((site for site in self.parking_sites(model) if site["id"] == parking_id and site["floor"] == initial_floor), None)
        if not site:
            raise ValueError("请选择初始楼层上的停车点。")
        if not site["point"]:
            raise ValueError(f"{initial_floor}F {site['label']} · {site['reason']}。")
        robots = self.state["robots"]
        serial = max(self.state.get("robot_serial", 0), max((int(robot["id"].split("-")[-1]) for robot in robots), default=0)) + 1
        robot = make_robot(serial, kind, site["point"], parking_id, battery, safety)
        robot["model"] = model
        robot["parking_charge_percent"] = parking_charge_percent
        robots.append(robot)
        counts = {key: sum(item["type"] == key for item in robots) for key in ROBOT_TYPES}
        self.state.update(robot_serial=serial, manual_fleet=True, fleet_counts=counts, preview=[], preview_due=0)
        self.event("创建机器人", f"{ROBOT_TYPES[kind]['name']} · {initial_floor}F {site['label']}", robot=robot["id"])
        self.save()
        return robot["id"]

    def jobs(self):
        return {job["id"]: dict(job) for job in self.conn.execute(
            """SELECT j.* FROM robot_jobs j WHERE warehouse_id=?
               AND status IN ('running','cancelling','blocked') AND robot IS NOT NULL""", (self.id,),
        )}

    def event(self, kind, detail, job=None, robot=None):
        self.conn.execute(
            "INSERT INTO robot_events(warehouse_id,job_id,robot,tick,kind,detail) VALUES (?,?,?,?,?,?)",
            (self.id, job, robot, self.state["tick"], kind, detail),
        )

    def update(self, job, **values):
        self.conn.execute(f"UPDATE robot_jobs SET {', '.join(key+'=?' for key in values)} WHERE id=? AND warehouse_id=?",
                          (*values.values(), job["id"], self.id))
        job.update(values)

    def remove_requests(self, robot):
        for lift in self.state["lifts"].values():
            lift["queue"] = [item for item in lift["queue"] if item["robot"] != robot["id"]]

    def vacate(self, robot):
        self.remove_requests(robot)
        robot.pop("yield_lift", None)
        robot.pop("yield_until", None)
        robot.update(job=None, path=[], wait=0, blocked=False, status="待命")

    def finish(self, job, status, reason=None):
        self.update(job, status=status, reason=reason, finished_at=time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()))
        self.event("完成" if status == "completed" else "取消", reason or "机器人已到达作业点。",
                   job["id"], job["robot"])

    def refresh_obstacles(self):
        for robot in self.state["robots"]:
            robot["check_route"] = True
            if robot["blocked"] and robot["job"]:
                self.update(self.jobs()[robot["job"]], status="running", reason=None)
                robot.update(blocked=False, path=[])
        self.conn.execute("UPDATE robot_jobs SET status='queued', reason=NULL WHERE warehouse_id=? AND status='blocked' AND robot IS NULL", (self.id,))

    def advance(self):
        state = self.state
        state["tick"] += 1
        self.advance_lifts()
        if state.get("walkers"):
            visitors.advance(self)
        jobs = self.jobs()
        if self.controller:
            self.controller.coordinate(self, jobs)
        for robot in state["robots"]:
            job = jobs.get(robot["job"])
            before = tuple(robot["point"])
            self.advance_robot(robot, job)
            # A cancelled return path cannot hold a place in the landing queue.
            if not robot["path"] and not robot["lift"]:
                self.remove_requests(robot)
            if robot.get("exiting"):
                origin = robot["exit_origin"]
                clearance = dispatch.radius(robot) + max(map(dispatch.radius, state["robots"])) + 3*paths.STEP
                if (not robot["path"] or robot["lift"] or not paths.sweep_hits_point(
                        origin, origin, robot["point"], clearance)):
                    robot.pop("exiting")
                    robot.pop("exit_origin")
            after = tuple(robot["point"])
            if after != before:
                trace = robot.setdefault("motion_trace", [])
                trace.append({"tick": state["tick"], "point": after})
                del trace[:-8]
        self.assign()
        if state["preview_due"] <= state["tick"]:
            updated = self.jobs()
            state["preview"] = dispatch.projected_queue(
                self.nav, state, [self.with_stations(row) for row in dispatch.pending_jobs(self.conn, self.id, 12)], updated)
            state["preview_due"] = state["tick"] + 12

    def assign(self):
        state = self.state
        # 排除正在执行、乘梯或交接药筐的车辆。监测机器人还受返停及连续巡检条件限制。
        available = [robot for robot in state["robots"]
                     if not robot["job"] and not robot["lift"] and not robot.get("custody_order")
                     and not robot.get("returning_after_pick") and not robot.get("dock") and not robot.get("charge_wait") and not robot.get("charge_target")
                     and (robot["type"] != "monitor" or tuple(robot["point"]) == tuple(robot["home"])
                          or robot.get("inspection_continue"))]
        pending = dispatch.pending_jobs(self.conn, self.id)
        macro = 0
        if (pending and available and self.controller and self.controller.batch_weights
                and all(j["kind"]=="inspection" and not j["requested_robot"] for j in pending)):
            pending, macro = batch_policy.plan(self, pending, self.controller.batch_weights)
        for index, row in enumerate(pending):
            if not available:
                continue
            job = self.with_stations(row)
            options, traces, transient = [], [], False
            kind = dispatch.robot_type(job)
            eligible = [robot for robot in state["robots"] if robot["type"] == kind
                        and job.get("requested_robot") in (None,robot["id"])]
            for robot in available:
                if robot["type"] != kind or job.get("requested_robot") not in (None, robot["id"]):
                    continue
                nav = self.nav.for_robot(robot)
                goals = dispatch.job_points(nav, job)
                offer = dispatch.bid(nav, state, robot, job, goals, dispatch.blockers(state, robot))
                if not offer:
                    # 带上其他车辆的位置算不出路线时，再暂时把这些车辆当作已让开来试一次。
                    # 如果这样能找到路，就可以先等车辆让开。
                    failures = []
                    clear = dispatch.bid(nav, state, robot, job, goals, failures=failures)
                    if clear:
                        transient = True
                        message = self.route_conflict(robot, clear["path"])
                    else:
                        message = failures[0]
                    traces.append(f"{robot['id']} · {message}")
                # 车上的电量比这单所需的最低电量少，现在就不能派这辆车。
                # 如果充电后可以达到要求，则按充电条件记下要充到多少。
                elif offer["required"] > robot["battery"]:
                    transient |= offer["required"] <= 100
                    if offer["required"] <= 100:
                        robot["charge_target"] = max(robot.get("charge_target", 0), offer["required"])
                    traces.append(f"{robot['id']} 需 {offer['required']:g}% 电量")
                else:
                    traces.append(f"{robot['id']} 预计 {offer['cost']} 步")
                    options.append((offer["cost"], robot["id"], robot, offer))
            if options:
                if (macro and batch_policy.reserve(self, job, options, macro)
                        or self.controller and self.controller.hold_inbound(self, job, options)):
                    reason = "目标层已有车辆执行任务，等待同层接续或梯口分流。"
                    if job["reason"] != reason:
                        self.update(job, reason=reason)
                    continue
                following = pending[index+1:index+3]
                if self.controller and "dispatch" in self.controller.heads and len(options) > 1:
                    _, _, robot, offer = self.controller.bid(self, job, options, following)
                else:
                    _, _, robot, offer = learning.select_bid(self, options, following)
                # 这辆车已经接了一项任务，先从可选车辆里移除。
                # 同一轮再处理下一项任务时，就不会把它同时派给另一项任务。
                available.remove(robot)
                self.remove_requests(robot)
                robot.pop("yield_lift", None)
                robot.pop("charge_target", None)
                robot.update(job=job["id"], path=offer["path"], blocked=False, wait=0, status="执行中")
                self.update(job, status="running", robot=robot["id"], target=offer["target"], reason=None)
                self.event("派车", "；".join(traces) + f"。选定 {robot['id']}。", job["id"], robot["id"])
                state["preview_due"] = 0
            else:
                active = any(robot not in available for robot in eligible)
                offline = any(lift["offline"] for lift in state["lifts"].values())
                reason = "；".join(traces) or f"等待{ROBOT_TYPES[kind]['name']}"
                if not eligible:
                    self.update(job, reason=f"当前仓库尚未配置{ROBOT_TYPES[kind]['name']}。")
                    continue
                if active or transient or offline:
                    if job["reason"] != reason:
                        self.update(job, reason=reason)
                else:
                    self.mark_blocked(None, job, reason)
        for robot in state["robots"]:
            robot.pop("inspection_continue", None)

    def mark_blocked(self, robot, job, reason, *, traffic=False):
        # 车辆已经不能沿旧路继续走，所以清空剩余路线。
        # 保留负责这单的车辆和目前做到的步骤，清障后才能接着做。
        if robot:
            self.remove_requests(robot)
            robot.pop("yield_lift", None)
            robot.pop("yield_until", None)
            robot.update(blocked=True, path=[], status="受阻", retry_traffic=traffic)
        self.update(job, status="blocked", reason=reason)
        self.event("受阻", reason, job["id"], job["robot"])
        self.state["preview_due"] = 0

    def advance_lifts(self):
        for key, lift in self.state["lifts"].items():
            if lift["offline"] or not lift["remaining"]:
                continue
            if lift["boarding"]:
                lift["boarding"] -= 1
                continue
            lift["remaining"] -= 1
            if lift["remaining"] == 0:
                lift["floor"] = lift["exit"][0] if lift["owner"] else lift["calling"]

    def reserve_approach(self, robot):
        """Queue before converging vehicles can occupy each other's turning space."""
        here = tuple(robot["point"])
        radius = dispatch.radius(robot) + max(map(dispatch.radius, self.state["robots"]))
        landing = here
        for destination, key in robot["path"]:
            if key:
                break
            landing = tuple(destination)
            if not paths.sweep_hits_point(here, here, landing, radius + 3*paths.STEP):
                return True
        else:
            return True
        lift = self.state["lifts"][key]
        queue = lift["queue"]
        if not any(item["robot"] == robot["id"] for item in queue):
            queue.append({"robot":robot["id"],"tick":self.state["tick"],"floor":here[0]})
            self.event("候梯", f"{self.nav.lifts[key]['code']} · {here[0]}F 候梯", robot["job"], robot["id"])
        if (queue[0]["robot"] != robot["id"] or (lift["owner"] and lift["exit"][0] == here[0])
                or self.exit_busy(robot, key)):
            robot["status"] = "候梯"
            return False
        return True

    def exit_busy(self, robot, key):
        # The cabin can leave immediately, but its passenger still needs the landing.
        for other in self.state["robots"]:
            if other is robot or other.get("exiting") != key:
                continue
            if other["point"][0] == robot["point"][0]:
                return True
        return False

    def take_lift(self, robot, point, key):
        if self.exit_busy(robot, key):
            return False
        nav = self.nav.for_robot(robot)
        lift = self.state["lifts"][key]
        spec = nav.lifts[key]
        here = tuple(robot["point"])
        if lift["offline"] or (point,key) not in nav.links.get(here, ()):
            return False
        cargo = self.carried_weight(robot)
        if cargo is None:
            return False
        weight = capacity.total_weight(robot, cargo)
        if weight > capacity.lift_limit(spec):
            return False
        request = next((item for item in lift["queue"] if item["robot"] == robot["id"]), None)
        if request is None:
            request = {"robot": robot["id"], "tick": self.state["tick"], "floor": here[0]}
            lift["queue"].append(request)
            self.event("候梯", f"{nav.lifts[key]['code']} · {here[0]}F 候梯", robot["job"], robot["id"])
        if lift["queue"][0] != request and not lift["owner"]:
            first = lift["queue"][0]["robot"]
            leader = next(item for item in self.state["robots"] if item["id"] == first)
            if leader["path"] and tuple(leader["path"][0][0]) == here:
                self.yield_landing(robot, key)
            return False
        if lift["queue"][0] != request:
            return False
        riders = lift["riders"]
        if lift.get("passenger"):
            return False
        if riders:
            if (not lift["boarding"] or tuple(lift["entry"]) != here or tuple(lift["exit"]) != point
                    or len(riders) >= capacity.lift_seats(spec) or None in riders.values()
                    or sum(riders.values()) + weight > capacity.lift_limit(spec)):
                return False
        elif lift["remaining"]:
            return False
        traffic = dispatch.blockers(self.state, robot)
        if not nav.passable(point, point, tuple(map(tuple, self.state["blocks"])), traffic):
            return False
        if lift["floor"] != here[0]:
            lift["calling"] = here[0]
            lift["remaining"] = 4 * abs(lift["floor"] - here[0])
            return False
        lift["queue"].pop(0)
        samples = lift["samples"].setdefault(str(here[0]), [])
        samples.append(self.state["tick"] - request["tick"])
        del samples[:-40]
        if not riders:
            lift.update(owner=robot["id"], remaining=paths.ride_steps(here, point), entry=here, exit=point,
                        boarding=5 if capacity.lift_seats(spec) > 1 else 0)
        riders[robot["id"]] = weight
        if len(riders) >= capacity.lift_seats(spec):
            lift["boarding"] = 0
        robot["lift"] = {"id": key, "exit": point}
        robot["path"].pop(0)
        robot["battery"] = max(0, robot["battery"] - dispatch.LIFT_ENERGY)
        self.event("进梯", f"{nav.lifts[key]['code']} · {here[0]}F → {point[0]}F", robot["job"], robot["id"])
        return True

    def yield_landing(self, robot, key):
        nav = self.nav.for_robot(robot)
        here = tuple(robot["point"])
        x, y = paths.coordinates(here)
        portals = [point for points in nav.landings.values() for point in points]
        choices = [point for point in nav.nearby(here[0], x, y, 3)
                   if dispatch.parked_clear(point, portals, nav.radius)]
        solution = nav.route(here, choices, tuple(map(tuple, self.state["blocks"])),
                                  dispatch.blockers(self.state, robot), offline=tuple(nav.lifts))
        if not solution or solution[0] > 6:
            return
        self.remove_requests(robot)
        robot.update(path=solution[1], wait=0, yield_lift=key)
        self.event("让行", f"驶离 {nav.lifts[key]['code']} 的出梯区，让先到车辆通行。", robot["job"], robot["id"])

    def replan(self, robot, job, traffic, *, reason, via=None):
        nav = self.nav.for_robot(robot)
        state = self.state
        # 先看任务现在做到哪一步，再决定该去哪里。
        # 从机器人此刻的位置开始找路，并用它此刻的载重检查能乘哪台电梯。
        goals = dispatch.job_points(nav, job) if job else (charging.destination(robot),)
        carried = self.carried_weight(robot, job)
        if carried is None:
            return False
        weight = capacity.total_weight(robot, carried)
        repair_needed = bool(robot["path"] and nav.model and via is None)
        repaired = repair(nav, robot, goals, state["blocks"], traffic) if repair_needed else None
        if repaired:
            route, stats = repaired
        else:
            solution = dispatch.route(nav, state, via or robot["point"], goals, traffic, weight)
            if solution is None:
                return False
            _, route = solution
            if via:
                route = [[via, None], *route]
            stats = dict(algorithm="A*")
        if robot.get("dock") and dispatch.movement_energy(route) + charging.DOCK_RESERVE > robot["battery"]:
            return False
        if reason == "处理交通拥堵" and route == [[tuple(point), lift] for point, lift in robot["path"]]:
            return False
        if job:
            station = dispatch.endpoint(robot["point"], route)
            finish, energy = station, dispatch.movement_energy(route)
            if job["kind"] == "inspection":
                energy += dispatch.INSPECTION_ENERGY
            home = dispatch.route(nav, state, finish, (tuple(robot["home"]),), weight=capacity.total_weight(robot))
            if not home:
                return False
            required = energy + dispatch.movement_energy(home[1]) + robot["safety_battery"]
            if required > robot["battery"]:
                if nav.chargers and required <= 100:
                    self.update(job, status="queued", robot=None, reason="绕行后需先补电")
                    self.event("暂停巡检", "绕行后续航不足，任务重新排队", job["id"], robot["id"])
                    self.vacate(robot)
                    robot.update(charge_target=required, status="等待充电")
                    return True
                return False
            self.update(job, target=goals[station])
            self.event("重规划", f"{stats['algorithm']} · {reason}，替换剩余路线（{len(route)} 段）。", job["id"], robot["id"])
        if repair_needed:
            robot["replan"] = dict(stats, count=robot.get("replan", {}).get("count", 0)+1)
        self.remove_requests(robot)
        robot.update(path=route, wait=0)
        return True

    def location(self, point):
        x, y = paths.coordinates(point)
        width, height = self.nav.floors[point[0]]
        return f"{point[0]}F ({x-width/2:g}, {height/2-y:g})"

    def route_conflict(self, robot, route):
        origin = tuple(robot["point"])
        for dest, key in route:
            dest = tuple(dest)
            peer = self.conflict(robot, dest, dest if key else origin)
            if peer:
                resource = self.nav.lifts[key]["code"] if key else "通道"
                return f"去程 {self.location(dest)} {resource} 等待 {peer['id']} 让行"
            origin = dest
        return "去程等待其他车辆让行"

    def conflict(self, robot, point, here=None):
        here = here or tuple(robot["point"])
        nav = self.nav.for_robot(robot)
        for peer in self.state["robots"]:
            if peer is robot or peer["lift"] or peer["point"][0] != here[0]:
                continue
            if not nav.passable(here, point, (), {tuple(peer["point"]): dispatch.radius(peer)}):
                return peer
        return None

    def pull_aside(self, robot, peer, *, full_lane=False):
        # Move one robot into a reachable pocket outside the other route.
        if not peer or robot.get("exiting") or peer.get("yield_until") or (not peer["job"] and peer["status"] not in ("等待返停","返停中","交通等待")):
            return False
        nav = self.nav.for_robot(robot)
        here = tuple(robot["point"])
        corridor = [tuple(peer["point"])]
        for point, key in (peer["path"] if full_lane else peer["path"][:8]):
            if key:
                break
            corridor.append(tuple(point))
        if len(corridor) == 1:
            corridor.append(here)
        portals = [p for group in nav.landings.values() for p in group]
        gap = nav.radius + dispatch.radius(peer)
        goals = [p for p in nav.nearby(here[0], *paths.coordinates(here), 7 if full_lane else 4)
                 if p != here and dispatch.parked_clear(p, portals, nav.radius)
                 and not any(paths.sweep_hits_point(p, p, q, gap) for q in corridor)]
        result = nav.route(here, goals, tuple(map(tuple, self.state["blocks"])),
                           dispatch.blockers(self.state, robot), offline=tuple(nav.lifts))
        if not result or not result[1] or len(result[1]) > 8:
            return False
        if robot["battery"] < robot["safety_battery"] + dispatch.movement_energy(result[1]):
            return False
        self.remove_requests(robot)
        robot.update(path=result[1], wait=0, yield_until=self.state["tick"] + len(result[1]) + (len(corridor) if full_lane else 8))
        self.event("让行", f"{here[0]}F 为 {peer['id']} 让行，退至临时避让点。", robot["job"], robot["id"])
        return True

    def retry_traffic(self, robot, job):
        # Older snapshots retained only the original traffic timeout message.
        if not job or self.state["tick"] % 12:
            return
        if not robot.get("retry_traffic", "通行资源持续占用" in (job["reason"] or "")):
            return
        traffic = dispatch.blockers(self.state, robot)
        if not self.replan(robot, job, traffic, reason="受阻自动恢复"):
            if not (self.controller and self.controller.traffic_policy and "team" in self.controller.heads
                    and self.controller.clear_return_lane(self, robot, self.state["robots"])):
                nav = self.nav.for_robot(robot)
                route = dispatch.route(nav, self.state, robot["point"], dispatch.job_points(nav, job),
                                       weight=capacity.total_weight(robot))
                if not route or not route[1] or route[1][0][1]:
                    return
                peer = self.conflict(robot, tuple(route[1][0][0]))
                if not self.pull_aside(robot, peer):
                    return
        if robot["job"] == job["id"]:
            self.update(job, status="running", reason=None)
            robot.update(blocked=False, wait=0, status="执行中", retry_traffic=False)
            self.event("恢复", "通行冲突重新规划，继续原任务。", job["id"], robot["id"])

    def advance_robot(self, robot, job):
        nav = self.nav.for_robot(robot)
        state = self.state
        if robot["lift"]:
            key = robot["lift"]["id"]
            lift = state["lifts"][key]
            robot["status"] = "电梯故障等待" if lift["offline"] else "乘梯中"
            exit_point = tuple(lift["exit"])
            traffic = dispatch.blockers(state, robot)
            if (not lift["remaining"] and not lift["offline"] and lift["owner"] == robot["id"]
                    and nav.passable(exit_point, exit_point, tuple(map(tuple, state["blocks"])), traffic)):
                robot["point"] = lift["exit"]
                lift["riders"].pop(robot["id"])
                lift["owner"] = next(iter(lift["riders"]), None)
                if not lift["owner"]:
                    lift.update(entry=None, exit=None)
                robot["lift"] = None
                robot.update(wait=0, status="已出梯", exiting=key, exit_origin=exit_point)
                self.event("出梯释放", f"{nav.lifts[key]['code']} · {robot['point'][0]}F",
                           robot["job"] if job else None, robot["id"])
            return
        if robot["job"] and job is None:
            self.vacate(robot)
        if robot["blocked"] and not robot.get("custody_order"):
            self.retry_traffic(robot, job)
            return
        if robot.get("custody_order"):
            return
        if job and job["phase"] == "pick_wait":
            return
        if not job and charging.advance(self, robot, nav):
            return
        if not job and not robot.get("dock") and tuple(robot["point"]) == tuple(robot["home"]):
            robot.pop("returning_after_pick", None)
            robot.update(path=[], wait=0, status="待命")
            return
        if robot["battery"] < dispatch.STEP_ENERGY:
            if job:
                self.mark_blocked(robot, job, "电量不足，车辆已停在当前位置。")
            else:
                self.remove_requests(robot)
                robot.update(path=[], status="电量不足，等待恢复")
            return
        traffic = dispatch.blockers(state, robot)
        if not robot["path"]:
            if state["tick"] < robot.get("yield_until", 0):
                robot["status"] = "让行等待"
                return
            retreating = robot.get("yield_until")
            yielding = robot.get("yield_lift")
            if yielding and (state["lifts"][yielding]["owner"] or state["lifts"][yielding]["queue"]):
                robot["status"] = "让行等待"
                return
            goals = dispatch.job_points(nav, job) if job else (charging.destination(robot),)
            if job and tuple(robot["point"]) in goals:
                robot.pop("yield_lift", None)
                self.arrived(robot, job)
                return
            if not self.replan(robot, job, traffic, reason="开始规划"):
                if retreating and job and state["tick"] - retreating < 24:
                    robot["status"] = "让行等待"
                elif retreating and job:
                    self.mark_blocked(robot, job, f"{robot['id']} · {robot['point'][0]}F 避让后通行资源持续占用，正在自动重试。", traffic=True)
                elif yielding and robot["wait"] < 36:
                    robot["wait"] += 1
                    robot["status"] = "让行等待"
                elif robot.get("dock"):
                    charging.release(self, robot, "无法到达")
                elif job:
                    robot.pop("yield_lift", None)
                    self.mark_blocked(robot, job, "当前阶段无法规划可达路线，请清除障碍后重试。")
                else:
                    robot["status"] = "等待返停"
                return
            robot.pop("yield_lift", None)
            robot.pop("yield_until", None)
            if not robot["path"]:
                return
        # Only meter horizontal travel. Dwell, lifts and charging keep the same clock.
        if not robot["path"][0][1]:
            speed = state.get("drive_speed",2)
            credit = robot.get("drive_credit",0) + speed*charging.TICK_SECONDS
            if credit+1e-9 < paths.STEP:
                robot["drive_credit"] = credit
                return
            robot["drive_credit"] = max(0,credit-paths.STEP)
        if self.controller and self.controller.local(self, robot, job, nav, traffic):
            return
        point, lift = robot["path"][0]
        point, here = tuple(point), tuple(robot["point"])
        blocks = tuple(map(tuple, state["blocks"]))
        def step_open(origin, destination, elevator):
            if elevator:
                load = self.carried_weight(robot, job)
                return ((destination,elevator) in nav.links.get(origin, ()) and load is not None and capacity.total_weight(robot, load) <= capacity.lift_limit(nav.lifts[elevator])
                        and not state["lifts"][elevator]["offline"] and nav.passable(destination, destination, blocks))
            return nav.passable(origin, destination, blocks)

        # 平时检查下一步。收到路线复查标记时，提前检查整条剩余路线。
        static_open = step_open(here, point, lift)
        if static_open and robot.pop("check_route", False):
            previous = here
            for destination, elevator in robot["path"]:
                destination = tuple(destination)
                if not step_open(previous, destination, elevator):
                    static_open = False
                    break
                previous = destination
        # 旧路线走不通时，先从当前位置试着找一条绕行路线。
        # 如果还是走不通，有任务的车就停下来并记录受阻原因，空车则等待返回停车点。
        if not static_open:
            if job and blocks and not lift and state.get("learning", {}).get("avoidance"):
                if "observe_until" not in robot and learning.choose(self, "cart", robot) == "wait":
                    robot["observe_until"] = state["tick"] + 4
                if state["tick"] < robot.get("observe_until", 0):
                    robot.update(status="交通等待", check_route=True)
                    return
            robot.pop("observe_until", None)
            if not self.replan(robot, job, traffic, reason="通道或电梯状态变化"):
                if job:
                    self.mark_blocked(robot, job, "剩余路线受通行或电梯载重限制，当前无可用绕行路线。")
                elif robot.get("dock"):
                    charging.release(self, robot, "路线受阻")
                else:
                    robot.update(path=[], status="等待返停")
            return
        robot.pop("observe_until", None)
        if not lift and not self.reserve_approach(robot):
            return
        can_move = self.take_lift(robot, point, lift) if lift else nav.passable(here, point, blocks, traffic)
        # 如果只是电梯还没到，或者前面有另一辆车，先等一等。
        # 等了一段时间后，程序会试着找一条绕行路线。
        if not can_move:
            robot["wait"] += 1
            robot["status"] = "候梯" if lift else "交通等待"
            if not lift and robot["wait"] >= 4:
                # A car closer to the door can be pinned by the FIFO rule
                # while blocking its own queue leader. Let it board first.
                for cabin in state["lifts"].values():
                    queue = cabin["queue"]
                    if len(queue) < 2 or queue[0]["robot"] != robot["id"]:
                        continue
                    peer = self.conflict(robot, point)
                    if peer and peer["status"] == "候梯":
                        for i, request in enumerate(queue[1:], 1):
                            if request["robot"] == peer["id"] and request["floor"] == here[0]:
                                queue.insert(0, queue.pop(i))
                                robot["wait"] = 0
                                self.event("梯口让行", f"{here[0]}F 让 {peer['id']} 先登梯", robot["job"], robot["id"])
                                return
            early = (not lift and job and robot["wait"] == 4
                     and learning.choose(self, "peer", robot) == "early")
            if early or (robot["wait"] % 12 == 0 and (not lift or not state["lifts"][lift]["remaining"])):
                if self.replan(robot, job, traffic, reason="处理交通拥堵"):
                    return
                peer = None if lift else self.conflict(robot, point)
                if job and peer and not robot.get("yield_until") and self.pull_aside(robot, peer):
                    return
                if robot["wait"] >= 36:
                    if job:
                        key = lift or robot.get("exiting") or next((k for _, k in robot["path"][:6] if k), None)
                        resource = nav.lifts[key]["code"] + " 梯口" if key else "通道"
                        detail = f"与 {peer['id']} 冲突" if peer else "等待通行"
                        self.mark_blocked(robot, job, f"{robot['id']} · {self.location(here)} {resource} {detail}，"
                                          "通行资源持续占用，正在自动重试。请检查通道及车辆位置。", traffic=True)
                    elif robot.get("dock"):
                        charging.release(self, robot, "持续拥堵")
                    else:
                        robot.update(path=[], wait=0, status="等待返停")
            return
        if not lift:
            robot["point"] = point
            robot["path"].pop(0)
            robot["battery"] = max(0, robot["battery"] - dispatch.STEP_ENERGY)
        robot.update(wait=0, status="乘梯中" if lift else "执行中" if job else "前往充电桩" if robot.get("dock") else "返停中")

    def carried_weight(self, robot, job=None, *, include_active=True):
        return 0

    def with_stations(self, row):
        return dict(row)

    def arrived(self, robot, job):
        if job["arrived_tick"] is None:
            self.update(job, arrived_tick=self.state["tick"])
            self.event("到站", "机器人到达床旁巡检点。", job["id"], robot["id"])
        if self.state["tick"] - job["arrived_tick"] < job["dwell_ticks"]:
            return
        robot["battery"] = max(0, robot["battery"] - dispatch.INSPECTION_ENERGY)
        robot["inspection_continue"] = True
        self.finish(job, "completed", "床旁巡检完成。")
        self.vacate(robot)
