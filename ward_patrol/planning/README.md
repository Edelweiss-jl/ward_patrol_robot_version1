# D* Lite 增量重规划

放置"网页网格地图 → D* Lite 规划 → 障碍变化增量重规划"这条链路的纯算法部分。
本目录不依赖 HTTP、不依赖 PyBullet，可单独测试；原有 A* 导航（`ward_patrol/maps/geometry.py`）保持不变。

## 文件说明

| 文件 | 用途 |
| --- | --- |
| [grid_map.py](grid_map.py) | 占据栅格：JSON 互转、邻接规则（禁贴墙角斜穿）、路径抽稀、病区楼层栅格化，以及内置演示场景。 |
| [dstar_lite.py](dstar_lite.py) | 标准 D* Lite（Koenig & Likhachev 2002）：`rhs`/`g` 维护、双分量键、`k_m` 起点补偿、`move_start` 与 `update_cells` 两个增量入口。 |
| [astar.py](astar.py) | 同栅格上的普通 A*，只作为"全图重搜"对照组，用于接口的 `compare` 指标和测试。 |

`__init__.py` 导出 `OccupancyGrid`、`DStarLite`、`grid_from_floor`、`demo_grid`。

## 使用方法

所有命令从项目根目录执行，解释器使用项目 venv。

```python
from ward_patrol.planning import DStarLite, demo_grid
from ward_patrol.planning.grid_map import DEMO_START, DEMO_GOAL

grid = demo_grid()
planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
planner.compute_shortest_path()      # 首次：完整搜索
path = planner.extract_path()        # 格子路径 [(row, col), ...]
planner.move_start(path[1])          # 机器人前进一格（增量，通常 0 次扩展）
planner.update_cells([path[6]], True)  # 发现新障碍（增量）
path = planner.extract_path()        # 路径已自动更新
```

网页侧调用 `ward_patrol_web/dstar_api.py` 的 `plan` / `update`，或直接访问 `/planner` 页面。

## 依赖、详细手册与扩展

只使用标准库，无额外依赖。算法说明、接口约定、实测数据和答辩要点见
[D* Lite 动态避障规划](../../docs/dstar-lite.md)；测试见 `tests/test_dstar_lite.py`。

新增同类功能放本目录；需要与仿真或调度耦合的部分不要写进来，放到 `runtime/` 或 `ward_patrol_web/`。
仿真车辆那边的衔接层就是按这条边界放在 `ward_patrol/runtime/dstar_nav.py`：
它只做"栅格 ↔ 米制折线"和"观测同步"，算法本身仍在本目录。
