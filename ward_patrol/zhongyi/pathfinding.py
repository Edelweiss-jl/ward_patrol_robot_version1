"""Grid navigation on the saved warehouse geometry, with elevator links."""
from collections import defaultdict
from heapq import heappop, heappush
from itertools import count
import math

from . import floorplan
from ward_patrol.maps.geometry import footprint, vehicle_height, fits_opening

STEP = .5
RADIUS = .29
DIAMETER = 2 * RADIUS
HEIGHT = .65
OBSTACLE_RADIUS = .30
OFFSETS = ((1, 0), (0, 1), (-1, 0), (0, -1))


def coordinates(point):
    return (point[1] + .5) * STEP, (point[2] + .5) * STEP


def nearby(level, x, y, rings):
    i, j = math.floor(x / STEP), math.floor(y / STEP)
    cells = [(level, a, b) for a in range(i-rings, i+rings+1)
             for b in range(j-rings, j+rings+1)]
    return sorted(cells, key=lambda point: (math.dist((x, y), coordinates(point)), point))


def sweep_hits_point(start, end, point, clearance):
    a, b, p = coordinates(start), coordinates(end), coordinates(point)
    dx, dy = b[0]-a[0], b[1]-a[1]
    length = dx*dx + dy*dy
    projection = ((p[0]-a[0])*dx + (p[1]-a[1])*dy) / length if length else 0
    projection = max(0, min(1, projection))
    return math.dist(p, (a[0]+projection*dx, a[1]+projection*dy)) < clearance


class Rectangle:
    def __init__(self, obj, padding=RADIUS):
        self.padding = padding
        self.id = obj["id"]
        self.x, self.y = obj["x"], obj["y"]
        angle = math.radians(obj["angle"])
        self.c, self.s = math.cos(angle), math.sin(angle)
        self.hx, self.hy = (value / 2 + padding for value in floorplan.fixture_dimensions(obj))
        self.rx = abs(self.c)*self.hx + abs(self.s)*self.hy
        self.ry = abs(self.s)*self.hx + abs(self.c)*self.hy

    def hit_fraction(self, a, b, clearance=RADIUS):
        def local(point):
            x, y = point[0]-self.x, point[1]-self.y
            return x*self.c + y*self.s, -x*self.s + y*self.c

        a, b = local(a), local(b)
        low, high = 0., 1.
        for start, end, bound in zip(a, b, (self.hx-self.padding+clearance, self.hy-self.padding+clearance)):
            delta = end - start
            if abs(delta) < 1e-10:
                if abs(start) > bound:
                    return None
                continue
            first, last = sorted(((-bound-start)/delta, (bound-start)/delta))
            low, high = max(low, first), min(high, last)
            if low > high:
                return None
        return low

    def intersects(self, a, b):
        return self.hit_fraction(a, b, self.padding) is not None


class Navigation:
    def for_robot(self, robot):
        model = robot.get("model")
        if not model:
            return self
        key = model["id"], footprint(model), vehicle_height(model)
        if key not in self.profiles:
            self.profiles[key] = Navigation(self.plan, model)
        return self.profiles[key]

    def nearby(self, level, x, y, rings):
        # Align ward cells with centre lines on the editor's half-metre grid.
        if self.model:
            return [(f, i-.5, j-.5) for f,i,j in nearby(level,x+STEP/2,y+STEP/2,rings)]
        return nearby(level,x,y,rings)

    def __init__(self, plan, model=None):
        self.plan, self.model, self.profiles = plan, model, {}
        self.radius = footprint(model) if model else RADIUS
        self.height = vehicle_height(model) if model else HEIGHT
        self.limits = []
        self.floors = {level: (floor["length"], floor["width"])
                       for level, floor in enumerate([plan, *plan.get("floors", [])], 1)}
        self.objects = {obj["id"]: obj for obj in plan["objects"]}
        self.lifts = {lift["id"]: lift for lift in plan.get("elevators", [])}
        self.buckets = defaultdict(list)
        self.solids = defaultdict(list)
        self.ward_rules = defaultdict(list)
        self.static_edges = {}
        self.repairs = {}
        self.chargers = {key: obj for key, obj in self.objects.items() if obj.get("charger")}
        # Charging pads remain assignable as parking bays.
        self.chargers.update({key:dict(obj,charger=obj["parking_power"])
                              for key,obj in self.objects.items() if obj.get("parking_power")})
        for obj in self.objects.values():
            kind = obj["kind"]
            if model and obj.get("models") and model["id"] not in obj["models"]:
                self.add_solid(obj.get("floor", 1), obj)
                continue
            if obj.get("ward_rule"):
                self.ward_rules[obj.get("floor", 1)].append((obj["ward_rule"], Rectangle(obj, self.radius)))
                continue
            if kind == "parking" or (kind == "area" and obj.get("height", 0) <= .04):
                continue
            if kind == "wall":
                wall = {**obj, "doors": [door for door in obj.get("doors", [])
                                       if len(door) == 2 or door[2] >= self.height]}
                for low, high, *heights in obj.get("doors", []):
                    if high-low <= 2*self.radius or heights and heights[0] < self.height:
                        self.limits.append(f"门宽 {high-low:g} m、净高 {heights[0] if heights else 2.1:g} m")
                for part in floorplan._wall_solids(wall):
                    self.add_solid(obj.get("floor", 1), part)
            else:
                self.add_solid(obj.get("floor", 1), obj)
        for lift in self.lifts.values():
            if lift.get("ward_landings"):
                continue
            for level in range(min(lift["stops"]), max(lift["stops"])+1):
                self.add_solid(level, lift)
        self.landings = {}
        self.links = defaultdict(list)
        for key, lift in self.lifts.items():
            landings = self.landings[key] = self.lift_landings(lift)
            for origin in landings:
                self.links[origin].extend((destination, key) for destination in landings if origin != destination)
        self.service_points = {}

    def add_solid(self, level, obj):
        solid = Rectangle(obj, self.radius)
        self.solids[level].append(solid)
        for i in range(math.floor(solid.x-solid.rx), math.floor(solid.x+solid.rx)+1):
            for j in range(math.floor(solid.y-solid.ry), math.floor(solid.y+solid.ry)+1):
                self.buckets[level, i, j].append(solid)

    def clear(self, level, a, b, ignore=None):
        length, width = self.floors[level]
        if any(not (self.radius < x < length-self.radius and self.radius < y < width-self.radius) for x, y in (a, b)):
            return False
        for i in range(math.floor(min(a[0], b[0])), math.floor(max(a[0], b[0]))+1):
            for j in range(math.floor(min(a[1], b[1])), math.floor(max(a[1], b[1]))+1):
                if any(solid.id != ignore and solid.intersects(a, b) for solid in self.buckets.get((level, i, j), ())):
                    return False
        return True

    def static_clear(self, start, end):
        key = (start, end) if start <= end else (end, start)
        if key not in self.static_edges:
            self.static_edges[key] = self.clear(start[0], coordinates(start), coordinates(end))
        return self.static_edges[key]

    def passable(self, start, end, blocks=(), traffic=()):
        if not self.static_clear(start, end):
            return False
        if start != end and start[0] == end[0]:
            a, b = coordinates(start), coordinates(end)
            for rule, area in self.ward_rules[start[0]]:
                if not area.intersects(a, b):
                    continue
                if rule == "one_way" and (b[0]-a[0])*area.c + (b[1]-a[1])*area.s < -1e-9:
                    return False
                if rule == "single_lane" and not area.intersects(a, a):
                    for other in traffic:
                        if other[0] == start[0]:
                            point = coordinates(other)
                            if area.intersects(point, point):
                                return False
        return (
            not any(point[0] == end[0] and sweep_hits_point(start, end, point, self.radius+OBSTACLE_RADIUS)
                    for point in blocks)
            and not any(point[0] == end[0] and sweep_hits_point(start, end, point, self.radius + (traffic[point] if isinstance(traffic, dict) else RADIUS))
                        for point in traffic)
        )

    def lift_landings(self, lift):
        def allowed(level):
            entry = lift.get("entries", {}).get(level)
            if self.model and entry and not fits_opening(self.model, entry, None if lift.get("ward_landings") else lift):
                self.limits.append(f"{lift['code']} 入口宽 {min(entry['width'],lift.get('door_width',math.inf)):g} m、净高 {lift.get('door_height',2.1):g} m 或车型限制")
                return False
            return True

        if lift.get("ward_landings"):
            result = []
            for level, x, y in lift["ward_landings"]:
                if not allowed(level):
                    continue
                point = next((cell for cell in self.nearby(level, x, y, 2)
                              if self.static_clear(cell, cell)), None)
                if point is not None:
                    result.append(point)
            return result
        if min(lift["length"], lift["width"], lift["door_width"]) <= 2*self.radius or lift.get("door_height", self.height) < self.height:
            self.limits.append(f"{lift['code']} 梯门宽 {lift['door_width']:g} m、净高 {lift.get('door_height',2.1):g} m，轿厢 {lift['length']:g} × {lift['width']:g} m")
            return []
        door, approach = floorplan.elevator_portal(lift)
        dx, dy = floorplan.ELEVATOR_DOORS[lift["door_side"]]
        result = []
        for level in lift["stops"]:
            if not allowed(level):
                continue
            for candidate in self.nearby(level, approach["x"], approach["y"], 2):
                x, y = coordinates(candidate)
                offset_x, offset_y = x-door["x"], y-door["y"]
                depth = offset_x*dx + offset_y*dy
                side = abs(offset_x*dy - offset_y*dx)
                if not self.radius < depth <= lift.get("approach_depth", floorplan.ELEVATOR_APPROACH_DEPTH) + STEP:
                    continue
                if side + self.radius >= lift["door_width"]/2:
                    continue
                if self.static_clear(candidate, candidate) and self.clear(
                        level, (x, y), (lift["x"], lift["y"]), ignore=lift["id"]):
                    result.append(candidate)
                    break
        return result

    def points(self, key):
        if key in self.service_points:
            return self.service_points[key]
        obj = self.objects.get(key)
        if not obj:
            return ()
        level = obj.get("floor", 1)
        length, width = floorplan.fixture_dimensions(obj)
        angle = math.radians(obj["angle"])
        c, s = math.cos(angle), math.sin(angle)
        x, y = obj["x"], obj["y"]
        offsets = [(0, 0)]
        if obj["kind"] == "rack" or obj["kind"] == "area" and obj.get("height", 0) > .04:
            offsets = [(0, direction*(width/2 + self.radius + .15)) for direction in (-1, 1)]
            offsets += [(direction*(length/2 + self.radius + .15), 0) for direction in (-1, 1)]
        result = set()
        for dx, dy in offsets:
            px, py = x+c*dx-s*dy, y+s*dx+c*dy
            for point in self.nearby(level, px, py, 1):
                if math.dist((px, py), coordinates(point)) <= .61 and self.clear(level, (px, py), coordinates(point)):
                    result.add(point)
                    if obj["kind"] == "parking":
                        break
        self.service_points[key] = tuple(sorted(result))
        return self.service_points[key]

    def route(self, start, goals, blocks=(), traffic=(), lift_wait=None, offline=()):
        goals = {point for point in goals if self.passable(point, point, blocks, traffic)}
        if not goals or not self.passable(start, start, blocks, traffic):
            return None
        levels = {point[0] for point in goals}
        connected = set(levels)
        while True:
            size = len(connected)
            for key, points in self.landings.items():
                served = {point[0] for point in points}
                if key not in offline and served & connected:
                    connected.update(served)
            if len(connected) == size:
                break
        if start[0] not in connected:
            return None
        portals = defaultdict(set)
        rides = defaultdict(list)
        for key, points in self.landings.items():
            if key in offline:
                continue
            for point in points:
                if point[0] in connected:
                    portals[point[0]].add(point)
                    rides[point].extend(other for other in points if other != point)
        # 先粗算当前位置离目标还有多远。这个估算会考虑跨楼层要乘梯，
        # 暂时不算绕开障碍和等电梯的时间，所以可以当作剩余代价的最低估计。
        estimate = lower_bound(goals, portals, rides)

        # 每次先看分数最小的位置。分数等于已经走过的代价加上剩余代价的估计。
        # 分数相同时，队列还会用已经走过的代价和序号来确定顺序。
        sequence = count()
        queue = [(estimate(start), 0, next(sequence), start)]
        costs = {start: 0}
        previous = {}
        lift_wait = lift_wait or {}
        while queue:
            _, cost, _, here = heappop(queue)
            # 同一个位置可能先用一条较远的路加进队列，后来又找到了更近的路。
            # 如果取出来的是较远那条路的旧记录，就跳过去。
            if costs[here] != cost:
                continue
            if here in goals:
                # 从目标倒着找：每个位置都记着自己是从哪里来的。一直倒着找回起点，
                # 再把这串位置反过来，就得到机器人应该按顺序走的路线。
                # 如果某一步要乘梯，也把这一步用到的电梯编号保留下来。
                path = []
                while here != start:
                    parent, lift = previous[here]
                    path.append([here, lift])
                    here = parent
                return cost, list(reversed(path))
            floor, x, y = here
            # 在同一层，可以试着往前后左右各走一步。
            # 如果当前位置是电梯停靠点，还可以试着乘电梯去它能到达的楼层。
            neighbors = [((floor, x+dx, y+dy), None) for dx, dy in OFFSETS]
            neighbors.extend((point, key) for point, key in self.links.get(here, ())
                             if point[0] in connected and key not in offline)
            for point, lift in neighbors:
                if lift is None:
                    if not self.passable(here, point, blocks, traffic):
                        continue
                    weight = 1
                else:
                    if not self.passable(point, point, blocks, traffic):
                        continue
                    # 跨楼层这一步要算两部分：坐电梯花的时间，以及在出发楼层等这台电梯的时间。
                    # 例如乘梯代价是 12，候梯代价是 5，加起来就是 17。没有候梯估计时按 0 算。
                    weight = ride_steps(here, point) + lift_wait.get((lift, floor), 0)
                # 把这一步加到已经走过的代价上。若这样到达下一个位置更省，
                # 就记下新的代价和从哪里来的，再把这个位置放进队列等待检查。
                new_cost = cost + weight
                if new_cost < costs.get(point, math.inf):
                    costs[point] = new_cost
                    previous[point] = here, lift
                    heappush(queue, (new_cost+estimate(point), new_cost, next(sequence), point))
        return None


def lower_bound(goals, portals, rides):
    """Ignore walls and waiting to get a lower bound via the elevator landing graph."""
    by_floor = defaultdict(list)
    for point in goals:
        by_floor[point[0]].append(point)
    boxes = {level: tuple((min(point[axis] for point in points), max(point[axis] for point in points))
                          for axis in (1, 2)) for level, points in by_floor.items()}

    def distance(point, destination):
        return abs(point[1]-destination[1]) + abs(point[2]-destination[2])

    def direct(point):
        box = boxes.get(point[0])
        if box is None:
            return math.inf
        return sum(max(low-value, value-high, 0) for value, (low, high) in zip(point[1:], box))

    costs = {point: direct(point) for level in boxes for point in portals.get(level, ())}
    queue = []
    for point, cost in costs.items():
        heappush(queue, (cost, point))
    while queue:
        cost, point = heappop(queue)
        if costs[point] != cost:
            continue
        edges = [(other, distance(point, other)) for other in portals[point[0]] if other != point]
        edges += [(other, ride_steps(point, other)) for other in rides[point]]
        for other, weight in edges:
            if cost + weight < costs.get(other, math.inf):
                costs[other] = cost + weight
                heappush(queue, (cost+weight, other))

    def estimate(point):
        transfer = min((distance(point, other) + costs.get(other, math.inf)
                        for other in portals.get(point[0], ())), default=math.inf)
        return min(direct(point), transfer)

    return estimate


def ride_steps(origin, destination):
    return 4 + 4 * abs(origin[0]-destination[0])
