"""D* Lite 与仿真车辆执行路径之间的衔接层。

为什么需要这一层
----------------
``ward_patrol.planning`` 里的 D* Lite 只认识栅格：格子坐标、格子代价；
而仿真里的车只认米制折线 ``robot.path``，而且每一段都必须通过
``Planner.segment`` 的"扫掠圆"检查才能真的开过去。

本模块负责三件事（也是答辩时的三层结构）：

1. **栅格化**：把当前楼层的墙体/床位/家具按车身半径膨胀成 ``OccupancyGrid``
   （复用 ``grid_from_floor``，与网页演示页是同一份代码，两边不会算出不同的地图）；
2. **在线避障**：把激光雷达观测到的动态障碍格子压进栅格，用 ``update_cells``
   做增量更新——只修复受影响的那几格，不重搜全图；
3. **折线化**：把格子路径转成"当前坐标 → 拐点 → 目标点"的米制折线，
   每一段都用 ``Planner.segment`` 校验过，保证车能照直线开过去。

两条硬约定（写错就会出"差一点到"或"卡死"的 bug）
--------------------------------------------------
- 路径首点严格等于车辆当前坐标，末点严格等于目标点。
  不能换成格子中心：仿真的到达判定是 ``dist(robot.xy, task.goal) < .01``，
  末点偏 10 cm 就永远差一点到不了，任务也就永远不结束。
- 一旦 D* Lite 给出的路径无法通过安全校验，本层返回**空路径**，
  由调用方回退到原有 A*。宁可慢一点，也不能下发一条车开不过去的路线。

状态管理
--------
每台车、每个楼层各一个 ``DStarNavigator``（栅格 6 KB 级别，不值得共享，
共享反而会让两台车的 g/rhs 互相污染）。D* Lite 实例跟着"当前航段"走：

- 换终点（新任务腿）→ 重建实例，做一次完整搜索；
- 只前进 / 只加障碍 → ``move_start`` / ``update_cells``，纯增量。
"""
import math
import time

from ward_patrol.maps.geometry import footprint
from ward_patrol.planning.dstar_lite import DStarLite
from ward_patrol.planning.grid_map import BLOCKED, grid_from_floor

# 折线捷径搜索窗口：每个锚点最多往后看这么多个候选点。
# 放开到全路径是 O(n²) 次 segment 检查，长路径会把一帧的预算吃光；
# 窗口 8（约 1.6 m）已经足够把栅格的"楼梯状"路径拉直。
SHORTCUT_WINDOW = 8

# 单次增量重规划的扩展预算 = 首次（建实例）搜索扩展数的倍数，且不低于下限。
# 为什么需要预算：把病区唯一通道整体封死时，受影响的是"半张图"，
# D* Lite 老老实实修复可能要扩展几千个节点（纯 Python 上百毫秒），
# 这时 A* 全图重搜反而便宜得多。超预算就让回退机制接管，别把仿真卡住。
LEG_CAP_FACTOR = 4
LEG_CAP_MIN = 2000


class DStarNavigator:
    """一台车在一块楼层上的 D* Lite 执行路径生成器。

    参数
    ----
    floor      : 地图文档里的 floor 字典（含 ``width`` / ``height`` / ``objects``）
    model      : 车型参数（用 ``footprint(model)`` 作为膨胀半径）
    resolution : 格子边长（米）。默认 0.2 m，与激光雷达的 ``CELL`` 一致，
                 观测格子与规划格子能一一对应，换算不会产生半格偏移。
    """

    def __init__(self, floor, model, resolution=.2):
        self.floor = floor
        self.floor_id = floor.get('id')
        self.model_id = model.get('id')
        self.resolution = float(resolution)
        self.radius = footprint(model)
        self.grid = grid_from_floor(floor, self.radius, self.resolution,
                                    name=f"{floor.get('name', self.floor_id)} · D* Lite")
        # 静态地图快照：观测过期要"擦掉"动态障碍时，用它判断某格是不是本来就挡着，
        # 避免把墙或床当成"已清除的障碍"擦掉。
        self.static = [list(row) for row in self.grid.cells]
        # 观测到的一个格子要按车身半径再膨胀，否则路径会贴着障碍边缘擦过去
        self.dilation = max(1, int(math.ceil(self.radius / self.resolution)))
        self.observed = set()     # 当前由观测压进栅格的格子
        self.leg = None           # dict(dstar=DStarLite, goal_cell=(row, col))
        self.metrics = dict(legs=0, rebuilds=0, replans=0, expansions=0, fallbacks=0,
                            last_expanded=0, last_ms=0., last_rebuild_expanded=0,
                            dynamic_cells=0, path_len=0)

    # ------------------------------------------------------------ 1. 观测障碍
    def obstacle_cells(self, points):
        """世界坐标点（通常是雷达命中的格子中心）→ 需要压成障碍的格子集合。

        每个观测点按 ``dilation`` 做方形膨胀：雷达只能看到障碍的**表面**，
        而规划需要的是"车身半径内不可通行"的区域，所以必须补上膨胀这一层，
        否则算出来的路径与障碍的真实间距会小于车身半径，被安全层拦停。
        """
        cells = set()
        margin = self.dilation
        grid = self.grid
        for x, y in points:
            row, col = grid.cell_at(x, y)
            for dr in range(-margin, margin + 1):
                for dc in range(-margin, margin + 1):
                    cell = (row + dr, col + dc)
                    if grid.in_bounds(cell):
                        cells.add(cell)
        return cells

    def _apply(self, cells, blocked):
        """把一批格子的通断变化交给 D* Lite（无实例时直接改栅格）。"""
        leg = self.leg
        dstar = leg['dstar'] if leg else None
        payload = []
        for cell in cells:
            if blocked and dstar is not None and cell == dstar.goal:
                # 目标格被障碍覆盖时 D* Lite 没有定义（rhs(goal) 恒为 0）。
                # 这里跳过，交给折线安全校验去否决路径，效果是"停在目标前等待"。
                continue
            if not blocked and self.static[cell[0]][cell[1]] == BLOCKED:
                continue
            payload.append(cell)
            if dstar is None:
                self.grid.set_blocked(cell, blocked)
        if dstar is None or not payload:
            return None
        return dstar.update_cells(payload, blocked)

    def sync(self, points):
        """把最新观测同步进栅格，返回每次增量更新产生的统计量。"""
        target = self.obstacle_cells(points)
        added = target - self.observed
        removed = self.observed - target
        self.observed = target
        stats = []
        if removed:                      # 障碍离开视野：把格子放开
            result = self._apply(removed, False)
            if result:
                stats.append(result)
        if added:                        # 新障碍：只修这些格子及其邻居
            result = self._apply(added, True)
            if result:
                stats.append(result)
        self.metrics['dynamic_cells'] = len(target)
        return stats

    # ---------------------------------------------------------- 坐标/格子换算
    def _approach(self, point, planner, limit=6):
        """找一个"车开得进去"的格子。

        不能直接取 ``cell_at``：地图按车身半径膨胀后，服务点旁边那一格的中心
        可能已经落进膨胀区（点在膨胀区外，格心在里）。所以要向外找最近的可通行格，
        并且用 ``planner.segment`` 确认车能从当前点直达该格心。
        """
        grid = self.grid
        cell = grid.clip(grid.cell_at(point[0], point[1]))
        if not grid.is_blocked(cell) and planner.segment(point, grid.world(cell)):
            return cell
        best = None
        for ring in range(1, limit + 1):
            for dr in range(-ring, ring + 1):
                for dc in range(-ring, ring + 1):
                    if max(abs(dr), abs(dc)) != ring:
                        continue
                    candidate = (cell[0] + dr, cell[1] + dc)
                    if not grid.in_bounds(candidate) or grid.is_blocked(candidate):
                        continue
                    center = grid.world(candidate)
                    if not planner.segment(point, center):
                        continue
                    distance = math.dist(point, center)
                    if best is None or distance < best[0]:
                        best = (distance, candidate)
            if best:
                return best[1]
        return None

    # -------------------------------------------------------------- 2/3. 规划
    def _build(self, start_cell, goal_cell):
        """新航段：新建 D* Lite 实例并做一次完整搜索。"""
        dstar = DStarLite(self.grid, start_cell, goal_cell)
        stats = dstar.compute_shortest_path()
        # 首次搜索不受限（这是出发前的固定成本），但后续增量更新要有天花板：
        # 大范围变化（封死唯一通道）用 A* 重搜更快，别让 D* Lite 硬扛。
        dstar.max_expansions = max(LEG_CAP_MIN, LEG_CAP_FACTOR * max(1, stats.get('expanded', 0)))
        self.leg = dict(dstar=dstar, goal_cell=tuple(goal_cell))
        self.metrics['legs'] += 1
        self.metrics['rebuilds'] += 1
        self.metrics['last_rebuild_expanded'] = stats.get('expanded', 0)
        return stats

    def route(self, start_xy, goal_xy, planner, obstacles=()):
        """算一条从 ``start_xy`` 到 ``goal_xy`` 的执行路径。

        ``planner`` 是调用方给的 A* ``Planner``（通常已经带上了封路和已观测障碍），
        本函数只借它做"这段直线安全吗"的判定，不做搜索。

        返回 ``dict(path=[[x,y], ...], stats={...}, source='dstar', reason='')``，
        路径不可用时 ``path`` 为空列表，调用方应回退 A*。
        """
        started = time.perf_counter()
        start_xy, goal_xy = tuple(start_xy), tuple(goal_xy)
        expanded, milliseconds = 0, 0.

        try:
            changes = self.sync(obstacles)
        except ValueError as exc:                 # 例如观测把目标格压成障碍
            self.leg = None
            return self._fail(str(exc), expanded, milliseconds)
        except RuntimeError as exc:               # 障碍太多，增量修复超预算
            self.leg = None
            return self._fail(f'增量重搜索超出预算（{exc}），交回 A*', expanded, milliseconds)
        for stats in changes:
            expanded += stats.get('expanded', 0)
            milliseconds += stats.get('ms', 0.)

        start_cell = self._approach(start_xy, planner)
        if start_cell is None:
            return self._fail('车辆当前所在位置不在可通行栅格内', expanded, milliseconds)
        goal_cell = self._approach(goal_xy, planner)
        if goal_cell is None:
            return self._fail('目标点四周没有可通行栅格', expanded, milliseconds)

        new_leg = self.leg is None or self.leg['goal_cell'] != goal_cell
        if new_leg:
            try:
                stats = self._build(start_cell, goal_cell)
            except (ValueError, RuntimeError) as exc:
                self.leg = None
                return self._fail(str(exc), expanded, milliseconds)
            expanded += stats.get('expanded', 0)
            milliseconds += stats.get('ms', 0.)
        elif self.leg['dstar'].start != start_cell:
            # 只前进了几格：km 补偿 + 局部修复，通常 0 次扩展
            try:
                stats = self.leg['dstar'].move_start(start_cell)
            except ValueError:
                stats = None
            except RuntimeError as exc:      # 增量搜索超出预算
                self.leg = None
                return self._fail(f'增量重搜索超出预算（{exc}），交回 A*', expanded, milliseconds)
            if stats:
                expanded += stats.get('expanded', 0)
                milliseconds += stats.get('ms', 0.)

        cells = self.leg['dstar'].extract_path()
        if not cells:
            return self._fail('当前障碍条件下起点与终点不连通', expanded, milliseconds)
        path = self._polyline(cells, start_xy, goal_xy, planner)
        if not path:
            return self._fail('增量路径无法通过折线安全校验', expanded, milliseconds)

        stats = dict(expanded=expanded, ms=round(milliseconds, 3), new_leg=new_leg,
                     dynamic_cells=len(self.observed), cells=len(cells),
                     path_cost=round(self.leg['dstar'].path_cost(cells) * self.resolution, 3))
        self.metrics['expansions'] += expanded
        self.metrics['last_expanded'] = expanded
        self.metrics['last_ms'] = stats['ms']
        self.metrics['path_len'] = len(path)
        if not new_leg and (changes or expanded):
            self.metrics['replans'] += 1
        stats['wall_ms'] = round((time.perf_counter() - started) * 1000, 3)
        return dict(path=path, stats=stats, source='dstar', reason='')

    def _fail(self, reason, expanded, milliseconds):
        self.metrics['fallbacks'] += 1
        self.metrics['last_expanded'] = expanded
        self.metrics['last_ms'] = round(milliseconds, 3)
        return dict(path=[], stats=dict(expanded=expanded, ms=round(milliseconds, 3),
                                        dynamic_cells=len(self.observed)), source='dstar',
                    reason=reason)

    def _polyline(self, cells, start_xy, goal_xy, planner, window=SHORTCUT_WINDOW):
        """格子路径 → 米制折线，并用 ``planner.segment`` 逐段验收。

        步骤：
        1. 先按栅格视线删掉共线中间格（便宜）；
        2. 换成世界坐标，首点用车真实位置、末点用精确目标点；
        3. 窗口式捷径：从锚点尽量往后连直线，连不过去就退回上一个安全点。
           因为每一步都问过 ``planner.segment``，产出的折线天然是可执行的。
        """
        thin = self.grid.simplify(cells)
        points = [start_xy] + [self.grid.world(cell) for cell in thin[1:]]
        if len(points) == 1:
            points.append(goal_xy)
        else:
            points[-1] = goal_xy
        result = [points[0]]
        index = 0
        while index < len(points) - 1:
            end = min(len(points) - 1, index + window)
            while end > index + 1 and not planner.segment(points[index], points[end]):
                end -= 1
            if not planner.segment(points[index], points[end]):
                return []
            result.append(points[end])
            index = end
        return [[round(x, 4), round(y, 4)] for x, y in result]

    # ---------------------------------------------------------------- 运维
    def reset(self):
        """丢弃当前航段（车辆被调度到别的楼层、任务作废等）。"""
        self.leg = None

    def snapshot(self):
        return dict(self.metrics, floor_id=self.floor_id, model_id=self.model_id,
                    resolution=self.resolution, grid=[self.grid.cols, self.grid.rows],
                    radius=round(self.radius, 3), dilation=self.dilation)

    def __repr__(self):
        return (f"DStarNavigator({self.floor_id}/{self.model_id}, "
                f"{self.grid.cols}x{self.grid.rows}, replans={self.metrics['replans']})")
