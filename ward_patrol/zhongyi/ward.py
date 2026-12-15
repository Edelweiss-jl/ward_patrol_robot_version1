"""Translate versioned ward maps and bedside jobs into Zhongyi's grid engine."""
from contextlib import contextmanager
import json
import math
import sqlite3

from ward_patrol.maps.elevators import normalize_elevators
from .pathfinding import Navigation
from . import dispatch, visitors
from .simulation import Simulation, initial_state


SQL = """
CREATE TABLE IF NOT EXISTS robot_runs (warehouse_id INTEGER PRIMARY KEY, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS robot_jobs (
    id INTEGER PRIMARY KEY, warehouse_id INTEGER NOT NULL, request_id TEXT,
    kind TEXT NOT NULL, priority INTEGER NOT NULL, destination TEXT NOT NULL,
    label TEXT NOT NULL, phase TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
    robot TEXT, reason TEXT, target TEXT, finished_at TEXT, arrived_tick INTEGER,
    requested_robot TEXT, dwell_ticks INTEGER NOT NULL,
    UNIQUE (warehouse_id, request_id)
);
CREATE TABLE IF NOT EXISTS robot_events (
    id INTEGER PRIMARY KEY, warehouse_id INTEGER NOT NULL, job_id INTEGER, robot TEXT,
    tick INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL
);
"""


def navigation(document):
    floors = document["floors"]
    levels = {level["id"]: i for i, level in enumerate(floors, 1)}
    sizes = [dict(length=level["width"], width=level["height"], height=3) for level in floors]
    objects = []
    all_objects = {obj["id"]: (level, obj) for level in floors for obj in level["objects"]}

    def at(level, obj):
        return obj["x"] + level["width"]/2, level["height"]/2 - obj["y"]

    for level in floors:
        parking_serial = 0
        taken = {o["parking_number"].strip().lower() for o in level["objects"] if o.get("parking_number")}
        for obj in level["objects"]:
            x, y = at(level, obj)
            kind = obj["kind"]
            base = dict(id=obj["id"], floor=levels[level["id"]], x=x, y=y,
                        models=obj.get("models"), angle=-obj.get("rotation", 0), length=obj["width"], width=obj["height"])
            if kind == "wall":
                openings = []
                angle = math.radians(obj.get("rotation", 0))
                for door in level["objects"]:
                    if door["kind"] not in ("door", "elevator") or door.get("wall_id") != obj["id"]:
                        continue
                    center = ((door["x"]-obj["x"])*math.cos(angle)
                              + (door["y"]-obj["y"])*math.sin(angle) + obj["width"]/2)
                    openings.append((max(0, center-door["width"]/2),
                                     min(obj["width"], center+door["width"]/2), door.get("door_height", 2.1)))
                objects.append(dict(base, kind="wall", size=obj["width"], doors=sorted(openings)))
            elif kind in ("bed", "furniture", "forbidden") or kind=="door" and obj.get("models"):
                if kind=="door":
                    objects.append(dict(base, kind="area", height=0))
                    continue
                objects.append(dict(base, kind="obstacle"))
            elif kind in ("one_way", "single_lane"):
                objects.append(dict(base, kind="area", area_type="aisle", height=0, ward_rule=kind))
            elif kind in ("parking", "service"):
                if kind=="parking" and not obj.get("charger") and obj.get("parking_charge",True):
                    number = obj.get("parking_number")
                    if not number:
                        parking_serial += 1
                        while f"p{parking_serial}" in taken:
                            parking_serial += 1
                        number = f"P{parking_serial}"
                    base["parking_power"] = dict(number=number,rate=obj.get("parking_rate",20),parking=True)
                objects.append(dict(base, kind="parking" if kind=="parking" else "area",
                                    area_type="aisle", height=0, charger=obj.get("charger")))
    elevators = []
    for lift in document["elevators"]:
        entries = {levels[f]: all_objects[l["entrance_id"]][1] for f,l in lift["landings"].items() if l.get("confirmed")}
        if lift.get("shaft"):
            stops = sorted(levels[floor_id] for floor_id, landing in lift["landings"].items()
                           if landing.get("confirmed"))
            if stops:
                elevators.append({**lift["shaft"], "id": lift["id"], "code": lift["name"], "stops": stops, "entries": entries})
            continue
        landings = []
        for floor_id, landing in lift["landings"].items():
            if not landing.get("confirmed"):
                continue
            level, exit_point = all_objects[landing["exit_id"]]
            landings.append((levels[floor_id], *at(level, exit_point)))
        if landings:
            elevators.append(dict(id=lift["id"], code=lift["name"], stops=[row[0] for row in landings],
                                  ward_landings=landings, entries=entries, max_robots=lift.get("capacity", 1)))
    return Navigation(dict(sizes[0], floors=sizes[1:], objects=objects, elevators=elevators))


class WardEngine:
    """Storage boundary for native Zhongyi dispatch, travel and lift boarding."""

    def __init__(self, document, database):
        document = normalize_elevators(document)
        self.conn = sqlite3.connect(database)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SQL)
        self.nav = navigation(document)
        self.levels = {floor["id"]: index for index, floor in enumerate(document["floors"], 1)}
        self.services = {obj["id"] for floor in document["floors"] for obj in floor["objects"]
                         if obj["kind"] == "service"}
        self.revision = f'{document["id"]}:{document["version"]}'
        try:
            self.simulation = self._load()
        except Exception:
            self.conn.close()
            raise

    def _load(self):
        row = self.conn.execute("SELECT state FROM robot_runs WHERE warehouse_id=1").fetchone()
        if row:
            state = json.loads(row["state"])
        else:
            state = initial_state(self.nav, self.revision, {"monitor": 0})
        if state["revision"] != self.revision:
            raise ValueError("此运行数据库属于其他地图版本。")
        return Simulation(self.conn, 1, self.nav, self.revision, state)

    @contextmanager
    def _mutation(self):
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            simulation = self._load()
            yield simulation
        self.simulation = simulation

    def create_robot(self, floor_id, parking_id, battery=100, safety=20, model=None, parking_charge_percent=50):
        if floor_id not in self.levels:
            raise ValueError("请选择初始楼层。")
        with self._mutation() as simulation:
            return simulation.create_robot("monitor", battery, safety,
                                           self.levels[floor_id], parking_id, model, parking_charge_percent)

    def set_drive_speed(self, speed):
        if type(speed) not in (float,int) or not .25 <= speed <= 2:
            raise ValueError("车速须在 0.25 至 2 米/秒之间")
        with self._mutation() as sim:
            sim.state["drive_speed"] = speed
            for robot in sim.state["robots"]:
                robot.pop("drive_credit",None)
            sim.event("调整车速",f"{speed:g} m/s")
            sim.save()

    def check_trip(self, robot, service_id):
        """Static round trip, excluding temporary traffic and carts."""
        nav = self.nav.for_robot(robot)
        job = dict(kind="inspection", phase="inspection", destination=service_id)
        state = dict(self.simulation.state, blocks=[])
        candidate = dict(robot, point=robot["home"])
        offer = dispatch.bid(nav, state, candidate, job, dispatch.job_points(nav, job))
        if not offer:
            limits = "、".join(dict.fromkeys(nav.limits))
            detail = f"。请检查{limits}" if limits else "。请检查通道、乘梯及返程路线"
            raise ValueError(f"无法往返，含留距通行直径 {2*nav.radius:.2f} m，车高 {nav.height:g} m{detail}")
        if offer["required"] > 100:
            raise ValueError("满电也无法完成往返并保留安全电量")
        return offer["path"]

    def update_cart(self, identity, location):
        if location is None:
            return self.edit_scene("remove", identity=identity)
        return self.edit_scene("cart", location[0], identity, location[1:])

    def edit_scene(self, kind, level=None, identity=None, location=None, seed=None):
        with self._mutation() as sim:
            key = visitors.edit(sim, kind, level, identity, location, seed)
            sim.save()
            return key

    def queue(self, request_id, service_id, *, robot_id=None, priority=2, dwell_ticks=0):
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("巡检请求编号无效。")
        if type(priority) is not int or not 1 <= priority <= 3:
            raise ValueError("巡检优先级须为 1 至 3。")
        if type(dwell_ticks) is not int or dwell_ticks < 0:
            raise ValueError("床旁停留步数须为非负整数。")
        if service_id not in self.services:
            raise ValueError("床旁巡检点不可通行。")
        with self._mutation() as simulation:
            if robot_id is not None and not any(robot["id"] == robot_id
                                                for robot in simulation.state["robots"]):
                raise ValueError("指定的巡检机器人不存在。")
            self.conn.execute(
                """INSERT INTO robot_jobs
                (warehouse_id,request_id,kind,priority,destination,label,phase,requested_robot,dwell_ticks)
                VALUES(1,?,'inspection',?,?,'床旁巡检','inspection',?,?)
                ON CONFLICT(warehouse_id,request_id) DO NOTHING""",
                (request_id, priority, service_id, robot_id, dwell_ticks))
            row = self.conn.execute("SELECT * FROM robot_jobs WHERE warehouse_id=1 AND request_id=?",
                                    (request_id,)).fetchone()
            if (row["destination"], row["requested_robot"], row["priority"], row["dwell_ticks"]) != (
                    service_id, robot_id, priority, dwell_ticks):
                raise ValueError("该请求编号已用于另一项巡检。")
            return row["id"]

    def advance(self):
        with self._mutation() as simulation:
            simulation.advance()
            simulation.save()

    def set_learning(self, dispatch, avoidance, heads=()):
        from .learning import VALUES
        from . import deep
        if not isinstance(heads, (list, tuple)) or any(h not in deep.HEADS for h in heads):
            raise ValueError("未知的深度学习策略")
        if heads and not deep.MODEL:
            raise ValueError("没有加载有效的深度策略模型")
        if heads and (dispatch or avoidance):
            raise ValueError("请选择一种学习模式")
        if type(dispatch) is not bool or type(avoidance) is not bool:
            raise ValueError("请选择有效的策略开关")
        if (dispatch or avoidance) and not VALUES:
            raise ValueError("未加载有效的强化学习策略，继续使用常规策略")
        with self._mutation() as sim:
            sim.state.pop("batch_plan", None)
            sim.state["deep"] = list(heads)
            settings = sim.state.setdefault("learning", {})
            settings.update(dispatch=dispatch, avoidance=avoidance)
            sim.event("切换策略", "深度策略 " + " / ".join(heads) if heads else "学习派车{}，学习避障{}".format(
                "开启" if dispatch else "关闭", "开启" if avoidance else "关闭"))
            sim.save()

    def close(self):
        self.conn.close()
