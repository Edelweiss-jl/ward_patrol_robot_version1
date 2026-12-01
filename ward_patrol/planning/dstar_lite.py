"""标准 D* Lite 增量重规划算法（Koenig & Likhachev, 2002）。

与项目原有 A* 的区别（答辩先讲这一句）
--------------------------------------
A*：每次环境变化都要"从起点重新搜索到终点"，之前算过的代价全部作废，
    重规划开销 ≈ 整张地图的搜索量。
D* Lite：从**终点反向**搜索，把每个格子的 g / rhs 值存下来；机器人前进或
    发现新障碍时，只把"受影响的那几条边"重新计算并继续搜索，
    已算好的部分继续复用。重规划开销只与变化的范围有关，与地图大小关系不大。
    这就是"增量重规划"（incremental replanning）。

三个核心概念
------------
1. g(s)   : 从 s 到终点的当前最优代价估计（搜索树上的值）。
2. rhs(s) : 一步前瞻值，rhs(s) = min_{s→s'} [ c(s,s') + g(s') ]，
            即"先走一步到 s'，再用 s' 的最优值"。终点 rhs = 0。
3. 一致 / 不一致 : g(s) == rhs(s) 叫一致（该格子已知最优）；否则不一致，
            需要放进优先队列 U 里等待修复。搜索目标就是让起点也一致。

为什么用两个分量作键
--------------------
键 K(s) = [ min(g,rhs) + h(start,s) + k_m , min(g,rhs) ]。
第一分量是"到终点代价下界 + 到起点启发值"，保证优先扩展有希望的格子；
第二分量用于打平局，保证算法终止性。
k_m 是"起点移动补偿"：机器人往前走一段后，旧的启发值全部偏大，
加上 k_m 就能复用旧队列，不必清空重排——这是 D* Lite 相对 D* 的关键改进。

边界处理
--------
- 起点被新障碍覆盖（障碍正好压在机器人脚下）：允许它暂时可通行，
  让车辆先驶出去，同时给出提示。真实工程里必然要写这条。
- 终点被障碍覆盖：直接报错，让前端重新选点。
- 起终点不连通：g(start) = ∞，返回空路径并说明原因。
"""
import heapq
import math
import time

INF = math.inf
SQRT2 = math.sqrt(2.0)


class PriorityQueue:
    """带惰性删除的优先队列。

    标准库 heapq 不支持"修改已有元素的键"，而 D* Lite 需要频繁改键。
    这里用"版本化"解决：``_keys[node]`` 永远记录节点当前的**有效**键，
    堆里允许残留旧条目，弹出时比对不一致就丢弃（惰性删除）。
    插入/改键都是 O(log n)，代码比手写索引堆短很多，便于讲解。
    """

    __slots__ = ('_heap', '_keys', '_counter')

    def __init__(self):
        self._heap = []
        self._keys = {}
        self._counter = 0  # 递增计数器，避免键完全相同时比较节点元组

    def __bool__(self):
        return bool(self._keys)

    def __len__(self):
        return len(self._keys)

    def insert(self, node, key):
        self._keys[node] = key
        self._counter += 1
        heapq.heappush(self._heap, (key, self._counter, node))

    def remove(self, node):
        self._keys.pop(node, None)

    def contains(self, node):
        return node in self._keys

    def key_of(self, node):
        return self._keys.get(node)

    def top_key(self):
        """当前最小键；队列空时返回 (∞, ∞)，便于直接参与比较。"""
        while self._heap:
            key, _, node = self._heap[0]
            if self._keys.get(node) == key:
                return key
            heapq.heappop(self._heap)  # 丢弃被改键后残留的旧条目
        return (INF, INF)

    def pop(self):
        """弹出最小键节点，返回 ``(node, key)``；空队列返回 ``(None, (∞, ∞))``。"""
        while self._heap:
            key, _, node = self._heap[0]
            if self._keys.get(node) == key:
                heapq.heappop(self._heap)
                del self._keys[node]
                return node, key
            heapq.heappop(self._heap)
        return None, (INF, INF)


class DStarLite:
    """网格上的 D* Lite 规划器。

    典型用法（与网页接口一一对应）::

        planner = DStarLite(grid, start, goal)
        planner.compute_shortest_path()          # 首次：完整搜索
        path = planner.extract_path()            # 拿到路径
        planner.move_start(next_cell)            # 机器人走一格（增量）
        planner.update_cells([cell], True)       # 发现新障碍（增量）
        path = planner.extract_path()            # 路径已自动更新

    所有"增量"入口内部都会自己调用 compute_shortest_path，
    调用方不需要（也不应该）再手动补一次全量搜索。
    """

    def __init__(self, grid, start, goal, max_expansions=None):
        self.grid = grid
        self.start = tuple(start)
        self.goal = tuple(goal)
        if not grid.in_bounds(self.start):
            raise ValueError('起点超出栅格范围')
        if not grid.in_bounds(self.goal):
            raise ValueError('终点超出栅格范围')
        if grid.is_blocked(self.goal):
            raise ValueError('终点位于障碍物上，请重新选择目标点')

        # 起点可能被障碍压住（障碍正好出现在机器人脚下），
        # 这时仍然允许它作为搜索起点，先让车辆驶出该格。
        self._escape = {self.start} if grid.is_blocked(self.start) else set()

        self.last_start = self.start   # 记作 D* Lite 里的 s_last
        self.km = 0.0                  # 起点移动补偿量
        self.g = {}                    # g(s)：字典实现，缺省视为 ∞
        self.rhs = {self.goal: 0.0}    # rhs(s)：终点 rhs = 0 是算法初始条件
        self.queue = PriorityQueue()
        self.queue.insert(self.goal, self.key(self.goal))

        # 统计量：用于前端展示"增量重规划到底省了多少搜索"
        self.expansions = 0            # 累计扩展（弹出并处理的节点数）
        self.replans = 0               # 增量重规划次数
        self.warnings = []
        self.max_expansions = max_expansions or max(4096, 16 * grid.rows * grid.cols)
        self.last_stats = dict(expanded=0, ms=0.0, path_cost=INF, path_len=0,
                               total_expanded=0, replans=0, warnings=[])
        if self._escape:
            self.warnings.append('起点被障碍占据，已允许车辆先驶出该格')

    # ---------------------------------------------------------------- 工具
    @staticmethod
    def heuristic(first, second):
        """八方向栅格的启发函数：octile 距离，绝不会高估真实代价。

        直走 1、斜走 √2 时，octile 距离正好等于无障碍最短路径长度，
        因此满足"可采纳（admissible）"，D* Lite 才保证最优。
        """
        dr, dc = abs(first[0] - second[0]), abs(first[1] - second[1])
        return (dr + dc) + (SQRT2 - 2.0) * min(dr, dc)

    def _blocked(self, cell):
        return cell not in self._escape and self.grid.is_blocked(cell)

    def _g(self, cell):
        return self.g.get(cell, INF)

    def _rhs(self, cell):
        return self.rhs.get(cell, INF)

    def key(self, cell):
        """优先队列键：(到终点代价下界 + 起点启发 + km, 到终点代价下界)。"""
        best = min(self._g(cell), self._rhs(cell))
        return (best + self.heuristic(self.start, cell) + self.km, best)

    @staticmethod
    def before(first, second, eps=1e-9):
        """键的"严格小于"比较，带浮点容差。

        为什么不能直接写 ``first < second``：键的第一分量由
        ``g(s) + h(start, s) + km`` 累加而来，两个格子走的是不同的加法顺序，
        数学上相等的一对键在浮点里可能差 1e-14。此时元组比较会退化到
        第二分量之前就下结论，把"其实更该先处理"的格子判成更大，
        主循环于是**提前退出**，留下一个偏小的 g(start)——表现为
        "明明还有别的门，却报不可达"或路径来回打转。

        容差内视为相等时交给第二分量裁决，与标准 D* Lite 的字典序语义一致。
        """
        if first[0] < second[0] - eps:
            return True
        if first[0] > second[0] + eps:
            return False
        return first[1] < second[1]

    # ------------------------------------------------------ 算法第 2 步
    def update_vertex(self, cell):
        """局部修复一个格子：重算 rhs，并决定它要不要进优先队列。

        rhs(s) = min_{s→s'} [ c(s,s') + g(s') ]，即"走一步再按邻居的最优值走"。
        只有 g ≠ rhs 的格子才需要留在队列里等待修复。
        """
        if cell != self.goal:
            if self._blocked(cell):
                # 变成障碍的格子不可能出现在路径上
                self.rhs[cell] = INF
            else:
                best = INF
                g = self.g
                for nxt, cost in self.grid.neighbors(cell):
                    candidate = cost + g.get(nxt, INF)
                    if candidate < best:
                        best = candidate
                self.rhs[cell] = best
        self.queue.remove(cell)
        if self._g(cell) != self._rhs(cell):
            self.queue.insert(cell, self.key(cell))

    # ------------------------------------------------------ 算法第 3 步
    def compute_shortest_path(self):
        """主循环：不断修复最"矛盾"的格子，直到起点一致（或队列耗尽）。

        循环继续的两个条件（缺一不可）：
        1. 队列最小键 < 起点的键 —— 还有比"起点当前估计"更值得处理的格子；
        2. 起点 g ≠ rhs         —— 起点自己还没算准。
        """
        started = time.perf_counter()
        expanded = 0
        while (self.before(self.queue.top_key(), self.key(self.start))
               or self._g(self.start) != self._rhs(self.start)):
            cell, old_key = self.queue.pop()
            if cell is None:
                break
            expanded += 1
            self.expansions += 1
            if expanded > self.max_expansions:
                raise RuntimeError('D* Lite 扩展节点超出上限，请缩小地图或提高分辨率')
            new_key = self.key(cell)
            if self.before(old_key, new_key):
                # 键变大：旧键已过期，按新键重新排队即可
                self.queue.insert(cell, new_key)
            elif self._g(cell) > self._rhs(cell):
                # 过一致：代价下降，采纳 rhs 并把好消息告诉邻居
                self.g[cell] = self._rhs(cell)
                for predecessor, _ in self._neighbors_all(cell):
                    self.update_vertex(predecessor)
            else:
                # 欠一致：代价上升（典型场景就是"新障碍切断了原路径"），
                # 先把自己作废，再让所有邻居重新评估，最后重新评估自己
                self.g[cell] = INF
                for predecessor, _ in self._neighbors_all(cell):
                    self.update_vertex(predecessor)
                self.update_vertex(cell)
        elapsed = (time.perf_counter() - started) * 1000.0
        path = self.extract_path()
        self.last_stats = dict(
            expanded=expanded,
            ms=round(elapsed, 3),
            path_cost=self.path_cost(path),
            path_len=len(path),
            total_expanded=self.expansions,
            replans=self.replans,
            warnings=list(self.warnings),
            reached=self.start == self.goal,
            reason='' if path else '当前障碍条件下起点与终点不连通',
        )
        return self.last_stats

    def _neighbors_all(self, cell):
        """所有可能与该格相邻的格子（含对角线），用于传播代价变化。

        注意这里不用 ``grid.neighbors``：那个函数会跳过障碍格，
        但"某个邻居变障碍"本身正是需要通知所有相邻格的事件，
        所以这里按几何邻域取，代价与可用性交给 update_vertex 判断。
        由于边权是对称的（直走 1、斜走 √2），前驱集合与后继集合相同。
        """
        row, col = cell
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr or dc:
                    nxt = (row + dr, col + dc)
                    if self.grid.in_bounds(nxt):
                        yield nxt, SQRT2 if dr and dc else 1.0

    # ------------------------------------------------------ 算法第 4 步
    def extract_path(self):
        """从起点贪心走向终点：每步选 c(s,s') + g(s') 最小的邻居。

        因为 g 值沿最优路径严格递减，这个贪心不会绕圈；
        外加一个步数上限作为保险，避免环境被外部改坏时死循环。
        """
        if self._g(self.start) == INF and self.start != self.goal:
            return []
        path = [self.start]
        current = self.start
        limit = 4 * self.grid.rows * self.grid.cols + 16
        g = self.g
        while current != self.goal:
            best_cost, best_cell = INF, None
            for nxt, cost in self.grid.neighbors(current):
                total = cost + g.get(nxt, INF)
                # 平局时优先选 g 更小（离终点更近）的格子，路径更直
                if total < best_cost - 1e-12 or (abs(total - best_cost) <= 1e-12
                                                 and best_cell is not None
                                                 and g.get(nxt, INF) < g.get(best_cell, INF)):
                    best_cost, best_cell = total, nxt
            if best_cell is None or best_cost == INF:
                return []
            current = best_cell
            path.append(current)
            if len(path) > limit:
                return []
        return path

    def path_cost(self, path=None):
        """路径代价（格子步数，斜走记 √2），不可达返回 ∞。"""
        path = self.extract_path() if path is None else path
        if not path:
            return INF
        total = 0.0
        for first, second in zip(path, path[1:]):
            dr, dc = abs(first[0] - second[0]), abs(first[1] - second[1])
            if max(dr, dc) != 1:
                return INF  # 路径不连续，视为无效
            total += SQRT2 if dr and dc else 1.0
        return total

    # ------------------------------------------------- 增量入口（重点）
    def move_start(self, cell):
        """机器人沿路径前进到 cell，只做增量更新。

        原理：起点整体前移 d，所有格子的启发值 h(start, s) 都变小 d，
        键会整体偏移。用 k_m += d 统一补偿，队列不用重建。
        """
        cell = tuple(cell)
        if cell == self.start:
            return self.last_stats
        if not self.grid.in_bounds(cell):
            raise ValueError('机器人位置超出栅格范围')
        if self.grid.is_blocked(cell):
            raise ValueError('机器人不能移动到障碍格')
        self.km += self.heuristic(self.last_start, cell)
        self.last_start = cell
        self.start = cell
        self.replans += 1
        return self.compute_shortest_path()

    def update_cells(self, cells, blocked=True):
        """障碍变化：新增（blocked=True）或清除（blocked=False）。

        只对"变了的那一格 + 它的 8 个邻居"调用 update_vertex，
        因为只有这些格子的出边代价发生了改变。这是增量性的来源：
        地图其余部分的 g / rhs 全部原样保留。
        """
        changed = []
        for cell in cells:
            cell = tuple(cell)
            if not self.grid.in_bounds(cell):
                continue
            if blocked and cell == self.goal:
                # 终点被堵住时算法没有意义（rhs(goal) 恒为 0），直接拒绝，
                # 由接口层提示用户"目标点被障碍覆盖"。
                raise ValueError('障碍覆盖了目标点，请移开障碍或重选目标点')
            if cell == self.start and blocked:
                # 障碍压在机器人脚下：保留该格可通行，让车先出去
                if '障碍出现在机器人所在格，已忽略该格' not in self.warnings:
                    self.warnings.append('障碍出现在机器人所在格，已忽略该格')
                continue
            if cell in self._escape:
                self._escape.discard(cell)
            if not self.grid.set_blocked(cell, blocked):
                continue
            changed.append(cell)
            for affected in [cell, *[nxt for nxt, _ in self._neighbors_all(cell)]]:
                self.update_vertex(affected)
        if not changed:
            # 没有任何格子真的变了（例如障碍压在机器人脚下被忽略）：
            # 不重算，但仍然把最新的提示信息带出去
            self.last_stats = dict(self.last_stats, warnings=list(self.warnings))
            return self.last_stats
        self.replans += 1
        stats = self.compute_shortest_path()
        stats['changed'] = len(changed)
        return stats

    # ---------------------------------------------------------------- 查询
    def current_path(self):
        return self.extract_path()

    def __repr__(self):
        return (f'DStarLite(start={self.start}, goal={self.goal}, '
                f'expansions={self.expansions}, replans={self.replans})')
