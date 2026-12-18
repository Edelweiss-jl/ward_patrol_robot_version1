"""D* Lite repair for the final same-floor leg of a ward trip."""
import math

from ward_patrol.planning.dstar_lite import DStarLite
from .pathfinding import STEP, OFFSETS


class WardGrid:
    """Keep native half-cell coordinates and test swept edges, including one-way rules."""
    def __init__(self, nav, level, blocks, traffic):
        self.nav, self.level = nav, level
        self.rows, self.cols = (math.ceil(size / STEP) for size in nav.floors[level])
        self.blocks = tuple(tuple(p) for p in blocks if p[0] == level)
        self.traffic = {p: radius for p, radius in traffic.items() if p[0] == level}

    def in_bounds(self, cell):
        x, y = cell
        return 0 <= x < self.rows and 0 <= y < self.cols

    def is_blocked(self, cell):
        point = (self.level, *cell)
        return not self.nav.passable(point, point, self.blocks, self.traffic)

    def neighbors(self, cell):
        x, y = cell
        for dx, dy in OFFSETS:
            nxt = x + dx, y + dy
            if self.in_bounds(nxt) and self.nav.passable((self.level, *cell), (self.level, *nxt),
                                                        self.blocks, self.traffic):
                yield nxt, 1


def repair(nav, robot, goals, blocks, traffic):
    here = tuple(robot['point'])
    goal = tuple(robot['path'][-1][0])
    if goal not in goals or goal[0] != here[0] or any(lift for _, lift in robot['path']):
        return None
    grid = WardGrid(nav, here[0], blocks, traffic)
    start, end = here[1:], goal[1:]
    if grid.is_blocked(start) or grid.is_blocked(end):
        return None
    identity = robot['id']
    planner = nav.repairs.get(identity)
    reused = bool(planner and planner.goal == end and planner.grid.level == here[0])
    try:
        if not reused:
            planner = DStarLite(grid, start, end, max_expansions=4096)
            nav.repairs[identity] = planner
            planner.compute_shortest_path()
        else:
            old = planner.grid
            planner.grid = grid
            # Check previously evaluated edges, including distant single-lane entrances.
            # Only changed vertices and their predecessors need cost repair.
            if old.blocks != grid.blocks or old.traffic != grid.traffic:
                for cell in list(planner.rhs):
                    if list(old.neighbors(cell)) != list(grid.neighbors(cell)):
                        planner.update_vertex(cell)
            if start == planner.start:
                planner.compute_shortest_path()
            else:
                planner.move_start(start)
        path = planner.extract_path()
    except (ValueError, RuntimeError):
        nav.repairs.pop(identity, None)
        return None
    if not path:
        return None
    route = [[(here[0], *cell), None] for cell in path[1:]]
    return route, dict(algorithm='D* Lite', reused=reused, expanded=planner.last_stats['expanded'])
