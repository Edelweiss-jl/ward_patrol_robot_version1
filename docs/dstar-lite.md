# D* Lite 动态避障路径规划

本模块在原有 A* 导航之外，增加一条"栅格 D* Lite → 增量重规划"的链路，两个消费方：

1. **网页演示**：`/planner` 页面，手动涂障碍看路径实时改道；
2. **仿真车辆**：`runtime/dstar_nav.py` 接在激光雷达与 `robot.path` 之间，
   车在 PyBullet 里行驶时遇到推车、行人就增量重规划（见第九节）。

它不改动原有仿真、调度、地图编辑和监控的接口：原有 A*、调度估算、电梯/窄通道/回充流程保持原样，
D* Lite 只在"行驶中检测到新障碍"这一件事上接管路径。

演示页面：启动 Web 服务后访问 `/planner`（工作台右上角有入口）。

```powershell
.\venv\Scripts\python.exe -m ward_patrol_web.server --no-mqtt --port 8000
# 浏览器打开 http://127.0.0.1:8000/planner
```

## 一、为什么要单独做 D* Lite

原有 A*（`ward_patrol/maps/geometry.py` 的 `Planner.route`）每次环境变化都要从起点重新搜索。
病房巡查的特点恰恰是"环境一直在变、车一直在动"：

- 车每走一步，之前算出的路径代价就过时了；
- 走廊里随时可能出现推车、轮椅、家属，检测到就要改道。

D* Lite 把搜索方向反过来（从终点向起点），把每个格子的 `g`/`rhs` 值保存下来。
机器人前进或发现新障碍时，只修复"受影响的那几条边"，其余结果全部复用。
因此重规划代价只与**变化范围**有关，与地图大小关系不大。

## 二、目录与职责

| 文件 | 职责 |
| --- | --- |
| `ward_patrol/planning/grid_map.py` | 占据栅格：把病区矩形地图离散成格子，也提供 JSON 互转、路径抽稀 |
| `ward_patrol/planning/dstar_lite.py` | D* Lite 算法本体 + 带惰性删除的优先队列 |
| `ward_patrol/planning/astar.py` | 同栅格上的普通 A*，只作为"全图重搜"对照组 |
| `ward_patrol/runtime/dstar_nav.py` | **仿真衔接层**：栅格化当前楼层、同步雷达观测、把格子路径折线化成可执行的 `robot.path` |
| `ward_patrol_web/dstar_api.py` | 会话管理、JSON 协议、地图转栅格；不依赖 HTTP 框架，也不依赖 PyBullet |
| `ward_patrol_web/static/planner.html/.js/.css` | 演示页面 |
| `tests/test_dstar_lite.py` | 算法正确性、增量性与接口流程测试 |
| `tests/test_dstar_nav.py` | 衔接层：端点、折线安全、绕行、吸附、膨胀 |
| `tests/test_dstar_runtime.py` | 仿真闭环：预热不改路径、堵门后增量重规划并到达、全堵死时等待 |

分层原因：算法层不认识 HTTP，接口层不认识 PyBullet，测试可以直接调用接口函数，
不需要启动仿真就能验证整条链路。

## 三、算法要点（答辩按这个顺序讲）

1. **`rhs` 一步前瞻值**：`rhs(s) = min_{s→s'} [c(s,s') + g(s')]`，终点 `rhs = 0`。
2. **一致 / 不一致**：`g(s) == rhs(s)` 表示该格已算准；不等就进优先队列等待修复。
3. **双分量键**：`K(s) = [min(g,rhs) + h(start,s) + k_m, min(g,rhs)]`。
   第一分量决定先扩谁，第二分量打平局、保证终止。
4. **`k_m` 起点补偿**：机器人移动 d 米后，旧键整体偏大 d，用 `k_m += d` 统一抵消，
   队列不必清空重建——这是 D* Lite 相对早期 D* 的关键改进。
5. **主循环**：反复弹出最小键的格子，过一致（`g > rhs`）就把 `rhs` 采纳为 `g`；
   欠一致（`g < rhs`，典型是"新障碍切断原路径"）就先置 `g = ∞`，再让所有邻居重算，
   直到起点也一致为止。
6. **两个增量入口**：
   - `move_start(cell)`：机器人沿路径前移，只更新 `k_m`；
   - `update_cells(cells, blocked)`：障碍变化，只更新变化格及其 8 个邻居。

## 四、从现有地图生成栅格

`grid_from_floor(floor, clearance, resolution)`：

1. 复用 `compile_floor` 拿到墙体/床位/家具矩形（与 A* 用的是同一套几何，保证环境一致）；
2. 每个矩形按 `clearance = 车身半径 + 5 cm` 膨胀后栅格化，格子中心落入即判为障碍；
3. 地图边界也按 `clearance` 内缩，避免路径擦墙；
4. `forbidden` 禁行区同样处理。

栅格同时是前端画布和后端算法的坐标系，两边不会算出不同的地图。

## 五、接口约定

所有坐标用**格子** `[row, col]`，`row` 对应世界坐标 +y 方向；世界坐标只在 `points` 字段出现。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/dstar/scene?kind=demo` | 内置演示场景（64×44 格，三个房间两道隔墙） |
| GET | `/api/dstar/scene?kind=map&map_id=&version=&floor_id=&resolution=&model_id=` | 从现有地图库取楼层转栅格 |
| GET | `/api/dstar/maps` | 可供选择的地图与楼层（前端下拉框） |
| POST | `/api/dstar/plan` | 首次规划，返回 `session_id` 与路径 |
| POST | `/api/dstar/update` | 机器人前进 / 新增障碍 / 清除障碍，增量重规划 |
| POST | `/api/dstar/reset` | 销毁会话 |
| GET | `/api/dstar/state` | 当前会话概况（调试用） |

`POST /api/dstar/plan`：

```json
{
  "map": {"rows": ["111...", "100..."], "resolution": 0.25, "origin": [-7.875, -5.375]},
  "start": [22, 3],
  "goal": [22, 60]
}
```

`POST /api/dstar/update`：

```json
{
  "session_id": "6e1038a72402",
  "robot": [23, 4],
  "obstacles": [[23, 14], [23, 15]],
  "remove": [],
  "compare": true
}
```

响应（节选）：

```json
{
  "session_id": "6e1038a72402",
  "start": [23, 4],
  "goal": [22, 60],
  "path": [[23, 4], [24, 5], "..."],
  "points": [[-6.9, 0.1], "..."] ,
  "reached": false,
  "stats": {"expanded": 74, "ms": 1.76, "path_cost": 51.5, "path_len": 50,
            "replans": 1, "move_expanded": 0, "obstacle_expanded": 74,
            "total_expanded": 361, "warnings": []},
  "baseline": {"name": "A*（全图重搜）", "expanded": 296, "ms": 0.9, "cost": 51.5},
  "saving": 0.75
}
```

`stats.expanded` 就是"这次重规划弹出了多少个节点"——答辩时最有说服力的数字。
`baseline` 只在 `compare=true` 时返回，是在同一张栅格、同一个起点终点上现跑的普通 A*。

## 六、前端交互

`/planner` 页面：

- 左侧画布：拖动放障碍、Shift 拖动擦除；工具下拉框里可改起点/终点触发重新规划；
- 右侧按钮：单步前进、连续巡航、前方随机出现障碍、重置场景、开启 A* 对照；
- 指标面板：本次扩展节点（并拆成"前进 / 障碍"两段）、耗时、重规划次数、路径长度；
  开启对照后还会显示 A* 的扩展节点数和"少扩展百分比"。

## 七、实测数据

内置演示场景 64×44 格（2816 格），点位见 `planner` 默认起终点。
A* 一列是"同一张图、同一个起点终点、现跑一次全图搜索"的结果。

| 场景 | D* Lite 扩展 | D* Lite 耗时 | A* 扩展 | A* 耗时 |
| --- | --- | --- | --- | --- |
| 首次规划（完整搜索） | 287 | 9.1 ms | 380 | 1.2 ms |
| 沿路径前进 1 步 | **0** | 0.001 ms | 279 | 0.84 ms |
| 前方 1 格新障碍 | 74 | 1.8 ms | 296 | 0.9 ms |
| 整列隔墙被封（大范围） | 1451 | 44.4 ms | 820 | 2.5 ms |

大栅格上差距更明显（200×120 = 24000 格，带横向隔墙的迷宫）：

| 场景 | D* Lite | A* |
| --- | --- | --- |
| 首次规划 | 12646 节点 / 242 ms | 12483 节点 / 32 ms |
| 之后每前进 1 步 | **0 节点 / 0.001 ms** | 11881 节点 / 31 ms |

**必须如实说明的三点**（答辩时主动讲，比被问出来好）：

1. 前进阶段 D* Lite 是 0 次扩展，A* 每步都要重搜一整遍——这是它的核心价值，
   也是巡查场景里发生频率最高的操作。首次规划的一次性开销约 8 步就能"赚回来"。
2. 本实现是纯 Python，单次扩展的常数比 A* 大（一次扩展要修复 8 个邻居的 `rhs`，
   还要两次堆操作），所以"1 格障碍"这种小改动虽然节点数少 4 倍，墙钟时间仍可能略慢。
   节点数是算法复杂度指标，墙钟时间还包含实现常数；换成编译型实现或更大比例尺后，
   节点数的优势会更直接地体现在时间上。
3. **大范围封路**（例如整面隔墙被封）时，D* Lite 需要把一整片已算好的代价"抬高"，
   反而可能比重新跑一次 A* 更贵。这与算法性质一致：D* Lite 适合"小范围、频繁"的变化，
   正好对应传感器逐格发现障碍的实际情形；若要做大范围封路，直接重规划更划算。

## 八、与原有导航的关系

两层分工，互不替代：

| 层 | 谁负责 | 用在哪 |
| --- | --- | --- |
| 连续米制 A*（`Planner.route`） | 原有代码，**未改动** | 调度估算、服务点可达性、电梯/窄通道/回充等特殊流程、回退兜底 |
| 栅格 D* Lite（本模块） | 新增 | 车辆行驶中的动态避障重规划（见第九节） |

两者共享 `compile_floor` 的同一套矩形几何，看到的是同一个环境；
网页演示页（`/planner`）与仿真车（`runtime/dstar_nav.py`）又共享同一个 `OccupancyGrid`，
所以"演示里看到的路径"和"车里跑的路径"不是两套算法。

## 九、接到 PyBullet 仿真车辆

### 9.1 三层结构

```
激光雷达命中格  (perception.CELL = 0.2 m)
      ↓ 按车身半径膨胀（半径 0.37 m → 膨胀 2 格）
OccupancyGrid（0.2 m/格，与雷达同格）
      ↓ move_start / update_cells        ← 纯增量
D* Lite 格子路径
      ↓ 折线化 + 逐段 Planner.segment 校验
robot.path（米制折线，首点=车当前位置，末点=精确目标点）
      ↓ move_robot 按段行驶（原有速度/转角/安全联锁不变）
PyBullet 车辆
```

衔接层是 `ward_patrol/runtime/dstar_nav.py::DStarNavigator`，
每车每层一个实例（自带栅格、观测集合、D* Lite 实例与统计量）。

### 9.2 两个接入点

| 接入点 | 所在文件 | 做什么 |
| --- | --- | --- |
| `dstar_refine_leg` | `runtime/perception.py`，由 `connect_robot_route` 触发 | **只预热**：建栅格、建实例、算一次完整搜索，不改写 `robot.path` |
| `dstar_route` | `runtime/perception.py::replan_observed_path` | 观测到堵塞后**接管重规划**：同步障碍 → 增量更新 → 折线 → 替换 `robot.path` |

`replan_observed_path` 的原有顺序被保留：先尝试"局部绕行后接回参考路线"（便宜且几乎总能成功），
不行才做整段重规划——此时优先 D* Lite，只有在它算不出来（不连通 / 折线过不了安全校验 / 超预算）
时才回退原来的 A* 全图重搜。事件 `route_replanned` 会带上 `planner=dstar_lite|astar` 与 `expanded`，
所以日志里能直接看出这一次是谁规划的。

### 9.3 三个关键取舍（都是踩出来的）

**① 首次路由不换成 D* Lite，只预热。**
一开始的实现是把下发的 A* 折线直接换成 D* Lite 折线，结果
`test_stage4` 的"三车共用一趟电梯"用例挂了：D* Lite 折线改变了出梯段的路点数，
而出梯完成判定对"1 个路点"用的是放宽半径（`2*radius`），2 个路点则要求 1e-6 精度，
时序一变，第三台车没赶上同一趟电梯，行程被拆成两趟。
结论：**电梯进出、窄通道让行、回充对接都依赖原路径的形状与路点数**，这些流程不能被动，
所以首次路由继续用 A*（也与调度估算完全一致），D* Lite 只接管"行驶中遇到新障碍"这一件事。
预热保证第一次避障时不是从零搜全图。

**② 观测格必须按车身半径膨胀。**
雷达只给出障碍**表面**那一格，直接拿它当障碍，规划出来的路径与障碍的真实间距会小于车身半径，
仿真里的 `dynamic_safety_clear` 就会把车拦停（表现为"明明绕开了却动不了"）。
所以观测格按 `ceil(radius/0.2)=2` 膨胀成 5×5，再交给 D* Lite。

**③ 折线逐段验收，并且末点用精确目标点。**
`_polyline` 用 `planner.segment`（扫掠圆）逐段验收捷径，任何一段过不了就退回上一格心；
末点必须严格等于服务点坐标——仿真的到达判定是 `dist(robot.xy, task.goal) < .01`，
换成格心（差 0.1 m）就会永远"差一点到"，任务不结束。

### 9.4 预算与兜底

大范围变化（例如唯一通道被整段封死）时，D* Lite 要抬高半张图的代价，纯 Python 下可能上百毫秒。
因此每次增量搜索都有预算：`max_expansions = max(2000, 4 × 首次搜索扩展数)`，
超预算就丢弃实例、如实报"超预算"并交回 A*。这条不会让仿真卡顿，也不会给出错误路径。

### 9.5 实测（仿真闭环）

12×12 m 双门场景（60×60 格，车半径 0.37 m），任务为"从停车点去北侧服务点"：

| 事件 | D* Lite 扩展 | 耗时 |
| --- | --- | --- |
| 分发时预热（完整搜索） | 869 | 26 ms（每段一次，出发前） |
| 推车堵住当前门洞 → 增量重规划 | 427 | 9.5 ms（走另一扇门，任务照常完成） |
| 沿路径前进（每帧） | **0** | 0.002 ms |

真实病区地图（`corridor`，18×14 m，90×70 格）：

| 场景 | D* Lite | 同栅格 A* |
| --- | --- | --- |
| 首次规划（含栅格化） | 566 节点 / 23 ms | 410 节点 / 1.3 ms |
| 前进到下一个拐点 | **0 节点 / 0.002 ms** | 每次都要重搜 |
| 前方 1 格新障碍（膨胀后封住通道） | 821 节点 / 28 ms | 约 1.5 ms |

结论要说清楚：**这套实现里 D* Lite 的墙钟时间不如 A***（纯 Python 常数大，
且这张图的自由空间基本是一条走廊，封一格就等于全局变化）。
它的价值在于"前进阶段 0 扩展"和"尽量少重算"的算法性质，以及作为答辩的算法实现；
真要在实车上跑，应该换成编译型实现或把栅格换成分层/稀疏结构。
这一点在第七节也说过，答辩时主动讲比被问出来好。

### 9.6 前端可见性

运行时快照多了 `dstar_metrics[r]`（`legs / rebuilds / replans / expansions / last_expanded /
last_ms / fallbacks / dynamic_cells`），工作台"测距与障碍"面板显示为：

> R1 … D\* Lite 增量重规划 3 次 · 本次扩展 427 节点 / 9.49 ms · 兜底 A\* 0 次


## 十、测试

```powershell
# 算法与接口（不需要 PyBullet、不需要启动服务）
.\venv\Scripts\python.exe -m unittest tests.test_dstar_lite tests.test_dstar_nav -v
# 仿真闭环（无头 PyBullet，约 2 秒）
.\venv\Scripts\python.exe -m unittest tests.test_dstar_runtime -v
```

`tests/test_dstar_lite.py` 覆盖：

| 用例 | 验证内容 |
| --- | --- |
| `test_neighbors_skip_blocks_and_corner_cutting` | 邻接规则、禁止贴墙角斜穿 |
| `test_first_plan_matches_astar` / `test_random_grids_match_astar` | 与 A* 的最优性一致（含随机图） |
| `test_move_start_is_incremental` | 前进 12 步扩展数恒为 0，累计扩展不增长 |
| `test_new_obstacle_triggers_incremental_update` | 新障碍后路径避开该格、代价与 A* 相同、扩展数更少 |
| `test_unblocking_restores_shorter_path` | 移除障碍后路径恢复 |
| `test_unreachable_returns_empty_path` | 完全封死时返回空路径并说明原因 |
| `test_goal_blocked_and_robot_cell_obstacle` | 终点被盖报错；障碍压在车下时放过该格 |
| `test_walk_and_replan_until_goal` | 模拟边走边发现障碍，140 步内到达终点 |

`test_walk_and_replan_until_goal` 就是"模拟机器人边走边发现障碍、动态重规划"的完整流程：
沿路径前进 → 每 10 步在眼前路径上"发现"一个新障碍 → 调 `/update` 增量重规划 →
断言不走进障碍格、响应可被浏览器解析、最终到达终点。

`tests/test_dstar_nav.py` 覆盖衔接层（纯算法，不启仿真）：

| 用例 | 验证内容 |
| --- | --- |
| `test_path_keeps_exact_endpoints` | 首点=车坐标、末点=精确目标点 |
| `test_path_avoids_walls` | 穿墙线段只允许出现在门洞里 |
| `test_blocked_door_reroutes_and_stays_incremental` | 堵住当前门洞改走另一扇门，且 `rebuilds` 仍为 1（没重建实例）、扩展数小于首次 |
| `test_advance_between_cells_costs_no_expansion` | 只前进不换终点 → 0 次扩展 |
| `test_removing_obstacles_restores_path` | 障碍撤掉后栅格恢复，不留"幽灵障碍" |
| `test_unreachable_returns_empty_path` | 两门都堵死 → 空路径 + 原因 + 兜底计数 |
| `test_observed_cells_dilate_by_vehicle_radius` | 观测格 5×5 膨胀 |
| `test_approach_snaps_to_reachable_free_cell` | 贴床服务点（点自由、格心被膨胀）自动吸附 |
| `test_wide_vehicle_keeps_more_distance` | 大车自由空间更少、1.4 m 门如实报不可达 |

`tests/test_dstar_runtime.py` 覆盖仿真闭环：

| 用例 | 验证内容 |
| --- | --- |
| `test_warmup_keeps_dispatched_path_untouched` | 预热不改写 A* 路径（路径是 A* 折线的尾部），但 `legs/rebuilds/expansions` 已就绪 |
| `test_cart_before_door_replans_incrementally_and_arrives` | 推车堵门 → `replans≥1`、`fallbacks=0`、`rebuilds=1`、事件带 `planner=dstar_lite`、零物理接触、任务完成 |
| `test_keeps_waiting_when_dstar_cannot_route` | 两门都堵死 → 任务不完成、零接触、车停在隔墙南侧等待 |

