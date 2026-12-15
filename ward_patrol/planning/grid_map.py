"""占据栅格地图：D* Lite 与网页画布共用的坐标系。

为什么需要这一层
----------------
D* Lite 是图搜索算法，只认识"节点 + 边权"，不认识墙、床、家具这些矩形；
而本项目的病区地图（``ward_patrol.maps.geometry``）是连续米制 + 旋转矩形。
两者之间必须有一个离散化的中间表示，于是有了 ``OccupancyGrid``：

    病区矩形（wall / bed / furniture，按机器人半径膨胀）
        ↓ 栅格化
    二维格子（0 可通行 / 1 障碍）
        ↓
    D* Lite 的搜索图  ←→  前端 canvas 的像素格

同一份格子既给算法搜索，也给前端渲染，两边不会算出不同的地图。

坐标约定（答辩时容易出错的地方，先讲清楚）
------------------------------------------
- 格子下标写作 ``(row, col)``；
- ``row`` 对应世界坐标的 +y 方向，``col`` 对应 +x 方向；
- 世界坐标 → 格子：``col = round((x - origin_x) / resolution)``；
- 画布上的 y 轴朝下，所以前端绘制时要翻转一次 ``y = canvas_h - (row + 1) * cell``。
"""
import math

from ward_patrol.maps.geometry import compile_floor, footprint, local_point

SQRT2 = math.sqrt(2.0)
FREE, BLOCKED = 0, 1

# 8 邻域：(行增量, 列增量, 边的代价)。直走 1，斜走 √2，与欧氏距离一致。
MOVES = ((1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
         (1, 1, SQRT2), (1, -1, SQRT2), (-1, 1, SQRT2), (-1, -1, SQRT2))


def _inflated_bound(rectangle, radius):
    """返回矩形膨胀 radius 后的轴对齐包围盒 (xmin, ymin, xmax, ymax)。

    旋转矩形用"外接盒"近似包围盒即可：只需保证不漏掉任何可能的格子，
    真正的判定仍由 ``_inside`` 精确执行。
    """
    angle = math.radians(rectangle.get('rotation', 0))
    cos, sin = abs(math.cos(angle)), abs(math.sin(angle))
    half_x = (rectangle['width'] * cos + rectangle['height'] * sin) / 2
    half_y = (rectangle['width'] * sin + rectangle['height'] * cos) / 2
    return (rectangle['x'] - half_x - radius, rectangle['y'] - half_y - radius,
            rectangle['x'] + half_x + radius, rectangle['y'] + half_y + radius)


def _inside(point, rectangle, radius):
    """点是否落在"膨胀后的矩形"内（圆角矩形，取到矩形的最近距离 ≤ radius）。

    这是把机器人当成半径 radius 的圆来做的保守近似：
    只要膨胀后的矩形碰到格子中心，该格子就被判为障碍，
    保证规划出的路径与墙体、床之间始终留出车身半径。
    """
    x, y = local_point(point, rectangle)
    dx = max(abs(x) - rectangle['width'] / 2, 0.0)
    dy = max(abs(y) - rectangle['height'] / 2, 0.0)
    return math.hypot(dx, dy) <= radius + 1e-9


class OccupancyGrid:
    """二维占据栅格。

    参数
    ----
    cells       : ``list[list[int]]``，``cells[row][col]``，1 表示障碍
    resolution  : 每格边长（米）
    origin      : ``(x, y)``，第 0 行第 0 列格子中心的世界坐标
    """

    __slots__ = ('cells', 'rows', 'cols', 'resolution', 'origin', 'name')

    def __init__(self, cells, resolution=.2, origin=None, name='栅格地图'):
        if not cells or not cells[0]:
            raise ValueError('栅格地图不能为空')
        self.cells = cells
        self.rows = len(cells)
        self.cols = len(cells[0])
        if any(len(row) != self.cols for row in cells):
            raise ValueError('栅格地图每一行的列数必须一致')
        self.resolution = float(resolution)
        if self.resolution <= 0:
            raise ValueError('栅格分辨率必须为正数')
        self.origin = (float(origin[0]), float(origin[1])) if origin else (0.0, 0.0)
        self.name = name

    # ------------------------------------------------------------------ 构造
    @classmethod
    def from_rows(cls, rows, resolution=.2, origin=None, name='栅格地图'):
        """从 ``["0011", "0100", ...]`` 这种字符串行构造，便于 JSON 传输。"""
        if not isinstance(rows, list) or not rows:
            raise ValueError('缺少栅格数据')
        cells = []
        for line in rows:
            if isinstance(line, str):
                cells.append([BLOCKED if char in '1#x' else FREE for char in line.strip()])
            elif isinstance(line, list):
                cells.append([BLOCKED if int(value) else FREE for value in line])
            else:
                raise ValueError('栅格行格式应为字符串或整数数组')
        return cls(cells, resolution, origin, name)

    @classmethod
    def from_json(cls, data):
        """接受前端传来的栅格对象：``{rows|grid, resolution, origin, name}``。

        同时兼容 ``grid`` 为二维整数数组的写法，方便手工构造测试数据。
        """
        if not isinstance(data, dict):
            raise ValueError('缺少栅格地图')
        rows = data.get('rows', data.get('grid', data.get('cells')))
        return cls.from_rows(rows, data.get('resolution', .2), data.get('origin'), data.get('name', '栅格地图'))

    def to_json(self):
        """序列化给前端：每行压缩成 ``"0011..."`` 字符串，体积最小。"""
        return dict(name=self.name, rows=self.to_rows(), cols=self.cols, row_count=self.rows,
                    resolution=self.resolution, origin=list(self.origin))

    def to_rows(self):
        return [''.join('1' if value else '0' for value in row) for row in self.cells]

    def copy(self):
        return OccupancyGrid([list(row) for row in self.cells], self.resolution, self.origin, self.name)

    # ------------------------------------------------------------ 基本查询
    def in_bounds(self, cell):
        row, col = cell
        return 0 <= row < self.rows and 0 <= col < self.cols

    def is_blocked(self, cell):
        """越界视为障碍：地图外的区域不允许车辆驶入。"""
        return not self.in_bounds(cell) or self.cells[cell[0]][cell[1]] == BLOCKED

    def set_blocked(self, cell, blocked=True):
        if not self.in_bounds(cell):
            return False
        value = BLOCKED if blocked else FREE
        if self.cells[cell[0]][cell[1]] == value:
            return False
        self.cells[cell[0]][cell[1]] = value
        return True

    def neighbors(self, cell):
        """生成 ``(邻居格子, 边代价)``。

        两条规则：
        1. 障碍格不出现在邻居里（障碍不能作为路径中间点）；
        2. 禁止"贴着墙角斜穿"——斜走要求两侧正交格子都空闲，
           否则机器人会从两张床的对角缝隙里挤过去。

        这里把 ``in_bounds`` / ``is_blocked`` 的判断展开成局部变量，
        是因为 D* Lite 每次重规划要调用它上万次，函数调用开销比算术本身还大。
        逻辑与前面的两个方法完全一致。
        """
        row, col = cell
        cells, rows, cols = self.cells, self.rows, self.cols
        for dr, dc, cost in MOVES:
            nxt_row, nxt_col = row + dr, col + dc
            if nxt_row < 0 or nxt_row >= rows or nxt_col < 0 or nxt_col >= cols:
                continue
            if cells[nxt_row][nxt_col]:
                continue
            if dr and dc and (cells[row + dr][col] or cells[row][nxt_col]):
                continue
            yield (nxt_row, nxt_col), cost

    def free_neighbors(self, cell):
        """只要邻居格子，不要代价（测试和可视化用）。"""
        return [nxt for nxt, _ in self.neighbors(cell)]

    # ------------------------------------------------------------ 坐标换算
    def world(self, cell):
        """格子中心的世界坐标（米）。"""
        return (self.origin[0] + cell[1] * self.resolution,
                self.origin[1] + cell[0] * self.resolution)

    def cell_at(self, x, y):
        """世界坐标 → 最近格子（可能越界，调用方需自行校验）。"""
        return (int(round((y - self.origin[1]) / self.resolution)),
                int(round((x - self.origin[0]) / self.resolution)))

    def clip(self, cell):
        """把越界格子夹到地图边界内。"""
        return (min(max(cell[0], 0), self.rows - 1), min(max(cell[1], 0), self.cols - 1))

    def nearest_free(self, cell, limit=12):
        """以 cell 为中心做一圈圈扩散，找到最近的空闲格。

        用途：地图上的停车点/服务点坐标可能刚好落在被膨胀的墙边上，
        这时吸附到最近的可行格，避免"起点被障碍占据"。
        """
        cell = self.clip(tuple(cell))
        if not self.is_blocked(cell):
            return cell
        best = None
        for radius in range(1, limit + 1):
            for dr in range(-radius, radius + 1):
                for dc in range(-radius, radius + 1):
                    if max(abs(dr), abs(dc)) != radius:
                        continue
                    candidate = (cell[0] + dr, cell[1] + dc)
                    if self.in_bounds(candidate) and not self.is_blocked(candidate):
                        distance = dr * dr + dc * dc
                        if best is None or distance < best[0]:
                            best = (distance, candidate)
            if best:
                return best[1]
        return None

    # ------------------------------------------------------------ 路径处理
    def path_world(self, path):
        """格子路径 → 世界坐标折线，直接给前端画线。"""
        return [list(self.world(cell)) for cell in path]

    def line_of_sight(self, first, second):
        """两格之间是否无遮挡（按 1/4 格步长采样，够用且实现简单）。"""
        (r0, c0), (r1, c1) = first, second
        steps = max(abs(r1 - r0), abs(c1 - c0)) * 4
        if steps == 0:
            return True
        for index in range(1, steps + 1):
            t = index / steps
            cell = (int(round(r0 + (r1 - r0) * t)), int(round(c0 + (c1 - c0) * t)))
            if self.is_blocked(cell):
                return False
        return True

    def simplify(self, path):
        """路径抽稀：删掉共线的中间格，前端线条更干净。

        注意：只做几何简化，不改变最优性论证——被删掉的格子都在
        保留点之间的直线上，且该直线经过视线检查。
        """
        if len(path) <= 2:
            return list(path)
        result = [path[0]]
        anchor = 0
        for index in range(2, len(path)):
            if not self.line_of_sight(path[anchor], path[index]):
                result.append(path[index - 1])
                anchor = index - 1
        result.append(path[-1])
        return result


def grid_from_floor(floor, clearance=.3, resolution=.2, name=None):
    """把一张病区楼层栅格化成 ``OccupancyGrid``。

    floor      : 地图文档里的 floor 字典（含 width/height/objects）
    clearance  : 膨胀半径（米），通常传车型的 ``footprint(model)``
    resolution : 格子边长（米）。0.2 m 在 20×16 m 病区约 100×80 格，
                 路径足够贴合，搜索量仍然很小。

    障碍来源：墙体/床位/家具（复用 ``compile_floor``，与 A* 完全同一套矩形，
    保证两种算法看到的是同一个环境）；禁行区单独按 forbidden 处理。
    """
    width, height = float(floor['width']), float(floor['height'])
    resolution = float(resolution)
    # 行列数按分辨率取整，格子中心以楼层中心为基准对称铺开；
    # 取整带来的半格误差由后面的"边界检查"兜住，不会漏出墙外。
    cols = max(1, int(round(width / resolution)))
    rows = max(1, int(round(height / resolution)))
    origin = (-width / 2 + resolution / 2, -height / 2 + resolution / 2)

    cells = [[FREE] * cols for _ in range(rows)]
    rectangles = [rect for rect in compile_floor(floor)]
    forbidden = [obj for obj in floor['objects'] if obj['kind'] == 'forbidden']

    def rasterize(rectangle, radius):
        xmin, ymin, xmax, ymax = _inflated_bound(rectangle, radius)
        # 包围盒 → 格子范围，再逐格精确判定
        col_lo = max(0, int(math.floor((xmin - origin[0]) / resolution)))
        col_hi = min(cols - 1, int(math.ceil((xmax - origin[0]) / resolution)))
        row_lo = max(0, int(math.floor((ymin - origin[1]) / resolution)))
        row_hi = min(rows - 1, int(math.ceil((ymax - origin[1]) / resolution)))
        for row in range(row_lo, row_hi + 1):
            y = origin[1] + row * resolution
            for col in range(col_lo, col_hi + 1):
                if cells[row][col]:
                    continue
                if _inside((origin[0] + col * resolution, y), rectangle, radius):
                    cells[row][col] = BLOCKED

    for rectangle in rectangles:
        rasterize(rectangle, clearance)
    for rectangle in forbidden:
        rasterize(rectangle, clearance)
    # 地图边界：车身半径贴边即算障碍，防止路径擦墙
    for row in range(rows):
        y = origin[1] + row * resolution
        for col in range(cols):
            x = origin[0] + col * resolution
            if abs(x) + clearance > width / 2 or abs(y) + clearance > height / 2:
                cells[row][col] = BLOCKED

    label = name or f"{floor.get('name', floor.get('id', '楼层'))} · {resolution:.2f} m/格"
    return OccupancyGrid(cells, resolution, origin, label)


def _block(cells, row_lo, row_hi, col_lo, col_hi):
    for row in range(row_lo, row_hi + 1):
        for col in range(col_lo, col_hi + 1):
            cells[row][col] = BLOCKED


def demo_grid(resolution=.25):
    """内置演示栅格：三个房间 + 两个带门洞的隔墙。

    布局（俯视，row 0 在下，col 0 在左）::

        +--------+----+--------+--------+
        |        |    |        |        |
        |  房间A 门  房间B   门   房间C  |   ← 目标在 C 房间右侧
        |        |    |        |        |
        +--------+----+--------+--------+

    从左到右要穿过两道隔墙，每道墙各留两个门洞。演示时往一个门洞里放障碍，
    D* Lite 会立刻改走另一个门洞——这正是"增量重规划"最直观的画面。
    本函数不依赖任何地图文件，测试和网页默认场景都用它。
    """
    cols, rows = 64, 44
    cells = [[FREE] * cols for _ in range(rows)]
    _block(cells, 0, 0, 0, cols - 1)              # 南外墙
    _block(cells, rows - 1, rows - 1, 0, cols - 1)  # 北外墙
    _block(cells, 0, rows - 1, 0, 0)              # 西外墙
    _block(cells, 0, rows - 1, cols - 1, cols - 1)  # 东外墙
    # 隔墙 1：col 21，门洞在 row 19~23 与 row 33~36
    _block(cells, 1, rows - 2, 21, 21)
    for row in (19, 20, 21, 22, 23, 33, 34, 35, 36):
        cells[row][21] = FREE
    # 隔墙 2：col 42，门洞在 row 8~11 与 row 27~30
    _block(cells, 1, rows - 2, 42, 42)
    for row in (8, 9, 10, 11, 27, 28, 29, 30):
        cells[row][42] = FREE
    # 中央房间加两块"设备"障碍，让路径有取舍
    _block(cells, 12, 16, 30, 33)
    _block(cells, 28, 31, 8, 12)

    width, height = cols * resolution, rows * resolution
    origin = (-width / 2 + resolution / 2, -height / 2 + resolution / 2)
    return OccupancyGrid(cells, resolution, origin, '内置演示病区')


# 演示场景的默认起终点（格子坐标），网页默认加载这一对
DEMO_START = (22, 3)
DEMO_GOAL = (22, 60)
