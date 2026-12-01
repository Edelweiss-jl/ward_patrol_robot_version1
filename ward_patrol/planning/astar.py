"""普通 A*：作为"全图重搜"的对照组。

这个模块不参与实际导航——项目原有的 A* 在 ``ward_patrol.maps.geometry`` 里，
用的是连续米制 + 线段碰撞检测。这里实现的是**同一张栅格上**的普通 A*，
只为了在演示页面和测试里回答一个问题：

    同样一次障碍变化，D* Lite 只扩展了 N 个节点，而 A* 要从起点重新搜 M 个节点。

两者用同一套格子、同一套边权、同一个启发函数，对比才有意义。
"""
import heapq
import math
import time

SQRT2 = math.sqrt(2.0)


def octile(first, second):
    dr, dc = abs(first[0] - second[0]), abs(first[1] - second[1])
    return (dr + dc) + (SQRT2 - 2.0) * min(dr, dc)


def astar_search(grid, start, goal):
    """从起点到终点的 A* 搜索（每次调用都是完整重搜）。

    返回 ``dict(path, expanded, ms, cost)``：
    - path     : 格子列表，不可达为空
    - expanded : 出队（实际处理）的节点数，用来和 D* Lite 的增量代价对比
    """
    started = time.perf_counter()
    start, goal = tuple(start), tuple(goal)
    if grid.is_blocked(start) or grid.is_blocked(goal):
        return dict(path=[], expanded=0, ms=0.0, cost=math.inf)
    if start == goal:
        return dict(path=[start], expanded=0, ms=0.0, cost=0.0)

    frontier = [(octile(start, goal), 0.0, 0, start)]
    costs = {start: 0.0}
    came_from = {}
    closed = set()
    expanded = 0
    counter = 0
    while frontier:
        _, cost, _, cell = heapq.heappop(frontier)
        if cell in closed:
            continue
        closed.add(cell)
        expanded += 1
        if cell == goal:
            path = [cell]
            while path[-1] in came_from:
                path.append(came_from[path[-1]])
            path.reverse()
            return dict(path=path, expanded=expanded,
                        ms=round((time.perf_counter() - started) * 1000.0, 3), cost=cost)
        for nxt, step in grid.neighbors(cell):
            candidate = cost + step
            if candidate < costs.get(nxt, math.inf) - 1e-12:
                costs[nxt] = candidate
                came_from[nxt] = cell
                counter += 1
                heapq.heappush(frontier, (candidate + octile(nxt, goal), candidate, counter, nxt))
    return dict(path=[], expanded=expanded,
                ms=round((time.perf_counter() - started) * 1000.0, 3), cost=math.inf)
