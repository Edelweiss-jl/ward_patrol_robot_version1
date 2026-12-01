"""网格地图上的 D* Lite 动态避障规划。

本包与原有的 ``ward_patrol.maps.geometry.Planner``（连续米制 + A*）并存：
- ``Planner`` 继续负责仿真内部的基础导航，行为保持不变；
- 本包负责"网页端下发网格地图 → D* Lite 规划 → 障碍变化时增量重规划"这一条链路。

模块划分：
- ``grid_map``   占据栅格（把病区矩形地图离散成格子，供算法和前端共用）
- ``dstar_lite`` 标准 D* Lite 算法本体（含优先队列）
- ``astar``      普通 A* 基线，仅用于对比"全图重搜"的扩展节点数
"""
from ward_patrol.planning.grid_map import OccupancyGrid, demo_grid, grid_from_floor
from ward_patrol.planning.dstar_lite import DStarLite

__all__ = ['OccupancyGrid', 'DStarLite', 'demo_grid', 'grid_from_floor']
