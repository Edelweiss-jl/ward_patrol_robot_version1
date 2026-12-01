"""D* Lite 的网页接口层。

职责划分（与项目现有分层保持一致）::

    server.py        只做 HTTP 解析/错误码，路由进来就交给本模块
    dstar_api.py     会话管理 + JSON 协议 + 地图转栅格（本文）
    planning/*.py    纯算法，不依赖 HTTP、不依赖前端

这样算法可以单独测试（tests/test_dstar_lite.py 直接调用本模块），
也不用为了跑路径规划而启动 PyBullet 仿真。

接口一览
--------
GET  /api/dstar/scene   取一张栅格场景（内置演示 / 现有地图库里的楼层）
GET  /api/dstar/maps    列出可转成栅格的地图及楼层（前端下拉框用）
POST /api/dstar/plan    首次规划，创建会话
POST /api/dstar/update  机器人前进 + 新增/清除障碍，增量重规划
POST /api/dstar/reset   销毁会话

坐标系统一用"格子" ``[row, col]``，世界坐标只在 ``points`` 字段里出现，
避免前端和后端对米制/像素的换算产生歧义。
"""
import threading
import time
import uuid
from collections import OrderedDict

from ward_patrol.maps.geometry import DEFAULT_MODELS, footprint
from ward_patrol.planning.astar import astar_search
from ward_patrol.planning.dstar_lite import DStarLite
from ward_patrol.planning.grid_map import (DEMO_GOAL, DEMO_START, OccupancyGrid,
                                           demo_grid, grid_from_floor)

MAX_SESSIONS = 24          # 同时保留的规划会话数，超出按最久未用淘汰
MAX_CELLS = 90000          # 单张栅格上限，防止误传极小分辨率把内存打满


class PlannerSession:
    """一次"从起点到终点"的规划会话。

    会话保存栅格与 D* Lite 实例，因此后续 update 请求可以复用已有的
    g / rhs 值——这正是"增量"能成立的前提；如果每次请求都新建实例，
    就等于每次都全图重搜了。
    """

    __slots__ = ('id', 'grid', 'planner', 'goal', 'name', 'created', 'steps',
                 'obstacles', 'history')

    def __init__(self, grid, start, goal, name='栅格规划'):
        self.id = uuid.uuid4().hex[:12]
        self.grid = grid
        self.goal = tuple(goal)
        self.name = name
        self.planner = DStarLite(grid, start, goal)
        self.created = time.time()
        self.steps = 0                 # 机器人移动步数
        self.obstacles = set()         # 用户/传感器新增的障碍格，便于撤销
        self.history = []              # 最近的操作记录，前端"事件"栏用

    def log(self, text):
        self.history.append(dict(text=text, at=round(time.time() - self.created, 2)))
        del self.history[:-40]


_SESSIONS = OrderedDict()
_LOCK = threading.RLock()


# ---------------------------------------------------------------- 工具函数
def _number(value, name, default=None):
    if value is None or value == '':
        if default is None:
            raise ValueError(f'缺少参数 {name}')
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f'参数 {name} 应为数字')
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f'参数 {name} 应为数字') from None


def _cell(value, name='格子'):
    """把 ``[row, col]`` / ``{"row":r,"col":c}`` 统一成整数元组。"""
    if isinstance(value, dict):
        value = [value.get('row'), value.get('col')]
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f'{name} 坐标应写成 [行, 列]')
    try:
        row, col = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        raise ValueError(f'{name} 坐标必须为整数') from None
    return (row, col)


def _cells(values, name='障碍物'):
    if values is None:
        return []
    if not isinstance(values, list):
        raise ValueError(f'{name} 应为坐标数组')
    return [_cell(value, name) for value in values]


def _model(model_id):
    return next((item for item in DEFAULT_MODELS if item['id'] == model_id), DEFAULT_MODELS[0])


def _floor(document, floor_id=None):
    floors = document.get('floors') or []
    if not floors:
        raise ValueError('地图没有楼层数据')
    if floor_id:
        floor = next((item for item in floors if item['id'] == floor_id), None)
        if floor is None:
            raise ValueError('所选楼层不存在')
        return floor
    return floors[0]


def _document(params, workspace):
    """取地图文档：优先用请求里直接带的 map，否则按 map_id/version 从地图库读。"""
    document = params.get('map')
    if isinstance(document, dict) and document.get('floors'):
        return document
    if workspace is None:
        raise ValueError('服务端没有地图库，请直接传入 map')
    map_id = params.get('map_id')
    version = int(_number(params.get('version'), '地图版本', 1))
    return workspace.census_map(map_id, version)


def _grid_from_params(params, workspace):
    """构造栅格：``kind=demo`` 用内置演示，``kind=map`` 用地图库里的楼层。"""
    kind = (params.get('kind') or 'demo').strip()
    if kind == 'map':
        document = _document(params, workspace)
        floor = _floor(document, params.get('floor_id'))
        model = _model(params.get('model_id'))
        resolution = min(max(_number(params.get('resolution'), '分辨率', .2), .05), 1.)
        # 车体半径决定膨胀量：转弯半径越小越贴边，但太贴近会擦墙，
        # 所以再留 5 cm 余量，和前端画出来的"安全边距"一致。
        clearance = footprint(model) + .05
        grid = grid_from_floor(floor, clearance=clearance, resolution=resolution,
                               name=f"{document.get('name', '病区')} · {floor.get('name', '')}")
        start, goal = _suggest_points(floor, grid)
        return grid, start, goal, dict(kind='map', model_id=model['id'],
                                       clearance=round(clearance, 3),
                                       map_id=document.get('id'), version=document.get('version'),
                                       floor_id=floor['id'])
    grid = demo_grid()
    return grid, DEMO_START, DEMO_GOAL, dict(kind='demo', model_id='small', clearance=.3)


def _suggest_points(floor, grid):
    """从楼层里挑一对默认起终点：停车位 → 服务点。

    找不到时退化为"任意两个相距最远的空闲格"，保证页面一打开就有可演示的场景。
    """
    def snap(obj):
        cell = grid.cell_at(obj['x'], obj['y'])
        return grid.nearest_free(cell)

    parking = next((obj for obj in floor['objects'] if obj['kind'] == 'parking'), None)
    service = next((obj for obj in floor['objects'] if obj['kind'] == 'service'), None)
    start = snap(parking) if parking else None
    goal = snap(service) if service else None
    if start and goal and start == goal:
        goal = None
    if start and goal:
        return start, goal
    # 兜底：取全图最左下与最右上的空闲格
    free = [(row, col) for row in range(grid.rows) for col in range(grid.cols)
            if not grid.is_blocked((row, col))]
    if len(free) < 2:
        raise ValueError('该楼层没有可通行的格子，请检查地图是否存在封闭区域')
    return free[0], free[-1]


def _check_size(grid):
    if grid.rows * grid.cols > MAX_CELLS:
        raise ValueError(f'栅格超过 {MAX_CELLS} 格，请把分辨率调大一些（如 0.3）')


def _store(session):
    with _LOCK:
        _SESSIONS[session.id] = session
        _SESSIONS.move_to_end(session.id)
        while len(_SESSIONS) > MAX_SESSIONS:
            _SESSIONS.popitem(last=False)


def _session(session_id):
    with _LOCK:
        session = _SESSIONS.get(session_id)
        if session is None:
            raise ValueError('规划会话已失效，请重新规划')
        _SESSIONS.move_to_end(session_id)
        return session


def _finite(value):
    """JSON 里不能出现 Infinity/NaN（浏览器 JSON.parse 会直接报错），
    不可达时代价统一写成 None，前端显示"无可用路径"。"""
    if value is None:
        return None
    if isinstance(value, float) and (value != value or value in (float('inf'), float('-inf'))):
        return None
    return value


def _payload(session, stats, extra=None):
    """统一响应体：前端只认这一种结构，渲染逻辑就不用写分支。"""
    planner = session.planner
    path = planner.extract_path()
    grid = session.grid
    stats = {key: _finite(value) for key, value in (stats or {}).items()}
    stats.setdefault('expanded', 0)
    stats.setdefault('ms', 0.0)
    body = dict(
        session_id=session.id,
        name=session.name,
        grid=dict(rows=grid.rows, cols=grid.cols, resolution=grid.resolution,
                  origin=list(grid.origin)),
        start=list(planner.start),
        goal=list(session.goal),
        path=[list(cell) for cell in path],
        points=grid.path_world(path),
        route=grid.path_world(grid.simplify(path)),
        steps=session.steps,
        reached=planner.start == session.goal,
        stats=stats,
        reason='' if path else ('已到达目标点' if planner.start == session.goal
                                else '当前障碍条件下起点与终点不连通'),
        history=session.history[-12:],
    )
    if extra:
        body.update(extra)
    return body


def _merge_stats(first, second):
    """把"前进"和"障碍变化"两次增量更新的统计量合成一份。

    额外给出 ``move_expanded`` / ``obstacle_expanded`` 两个分量，
    前端可以分别显示"前进花了多少搜索"和"障碍花了多少搜索"——
    前者通常是 0，正是 D* Lite 相对 A* 的核心优势。
    """
    if first is None and second is None:
        return {}
    if first is None:
        merged = dict(second)
        merged['move_expanded'] = 0
        merged['obstacle_expanded'] = second.get('expanded', 0)
        return merged
    if second is None:
        merged = dict(first)
        merged['move_expanded'] = first.get('expanded', 0)
        merged['obstacle_expanded'] = 0
        return merged
    merged = dict(second)
    merged['expanded'] = first.get('expanded', 0) + second.get('expanded', 0)
    merged['ms'] = round(first.get('ms', 0.) + second.get('ms', 0.), 3)
    merged['move_expanded'] = first.get('expanded', 0)
    merged['obstacle_expanded'] = second.get('expanded', 0)
    return merged


# ---------------------------------------------------------------- 场景接口
def scene(params, workspace=None):
    """GET /api/dstar/scene：返回栅格 + 默认起点终点。

    前端打开页面时先调这个，拿到 ``rows`` 后自己画格子；
    点击"规划"时再把 ``rows`` 原样发回 /plan，
    这样后端不需要猜前端用的是哪张图。
    """
    grid, start, goal, meta = _grid_from_params(params, workspace)
    _check_size(grid)
    return dict(map=grid.to_json(), start=list(start), goal=list(goal), **meta)


def maps(workspace):
    """GET /api/dstar/maps：给前端下拉框用的地图清单（含楼层）。"""
    if workspace is None:
        return dict(maps=[])
    entries = []
    for document in workspace.maps.list_with_names():
        entries.append(dict(id=document['id'], version=document['version'],
                            name=document.get('display_name') or document.get('name'),
                            floors=[dict(id=floor['id'], name=floor.get('name', floor['id']),
                                         width=floor.get('width'), height=floor.get('height'))
                                    for floor in document.get('floors', [])]))
    return dict(maps=entries, models=[dict(id=m['id'], name=m['name']) for m in DEFAULT_MODELS])


# ---------------------------------------------------------------- 规划接口
def plan(command, workspace=None):
    """POST /api/dstar/plan：首次规划（完整搜索），并建立会话。"""
    grid_data = command.get('map') or command.get('grid')
    if grid_data:
        grid = OccupancyGrid.from_json(grid_data)
        meta = dict(kind=command.get('kind', 'custom'), model_id=command.get('model_id'))
        start = _cell(command.get('start'), '起点')
        goal = _cell(command.get('goal'), '终点')
    else:
        # 允许不传地图，直接按 kind 取场景（网页"重置"按钮走这条路）
        grid, start, goal, meta = _grid_from_params(command, workspace)
    _check_size(grid)
    if not all(grid.in_bounds(point) for point in (start, goal)):
        raise ValueError('起点或终点超出栅格范围')

    planner = DStarLite(grid, start, goal)
    stats = planner.compute_shortest_path()
    session = PlannerSession(grid, start, goal, name=command.get('name') or grid.name)
    session.planner = planner
    session.log(f'首次规划：扩展 {stats["expanded"]} 个节点，'
                f'路径 {stats["path_len"]} 格' if stats['path_len'] else '首次规划：不可达')
    _store(session)
    return _payload(session, stats, meta)


def update(command, workspace=None):
    """POST /api/dstar/update：边走边发现障碍，增量重规划。

    请求字段：
    - session_id : plan 返回的会话号
    - robot      : 机器人当前位置 [row, col]（可选，只前进不改障碍）
    - obstacles  : 新检测到的障碍格子数组（可选）
    - remove     : 要清除的障碍格子数组（可选）
    - compare    : 是否同时跑一次 A* 全图搜索做对照（默认 false）
    """
    session = _session(command.get('session_id'))
    planner = session.planner
    compare = bool(command.get('compare'))

    with _LOCK:
        move_stats = None
        robot = command.get('robot')
        if robot is not None:
            cell = _cell(robot, '机器人位置')
            if cell != planner.start:
                move_stats = planner.move_start(cell)
                session.steps += 1
                if session.steps % 5 == 1:
                    session.log(f'机器人前进到 {list(cell)}：扩展 '
                                f'{move_stats["expanded"]} 个节点，{move_stats["ms"]} ms')

        removed = _cells(command.get('remove'), '需清除的障碍')
        obstacles = _cells(command.get('obstacles'), '新增障碍')

        change_stats = None
        if removed:
            session.obstacles.difference_update(removed)
            change_stats = planner.update_cells(removed, False)
            session.log(f'清除 {len(removed)} 个障碍：扩展 {change_stats["expanded"]} 个节点')
        if obstacles:
            change_stats = _merge_stats(change_stats, planner.update_cells(obstacles, True))
            session.obstacles.update(obstacles)
            session.log(f'新增 {len(obstacles)} 个障碍：扩展 {change_stats["expanded"]} 个节点')
        if move_stats is None and change_stats is None:
            stats = dict(planner.last_stats)
        else:
            stats = _merge_stats(move_stats, change_stats)
        stats['replans'] = planner.replans
        stats['total_expanded'] = planner.expansions

        extra = {}
        if compare:
            # 对照组：在同一张栅格、同一个起点终点上跑普通 A*（全图重搜）
            baseline = astar_search(session.grid, planner.start, session.goal)
            expanded = stats.get('expanded', 0)
            extra['baseline'] = dict(
                name='A*（全图重搜）',
                expanded=baseline['expanded'],
                ms=baseline['ms'],
                cost=None if baseline['cost'] == float('inf') else round(baseline['cost'], 3),
                path_len=len(baseline['path']),
            )
            extra['saving'] = (None if not baseline['expanded']
                               else round(1 - expanded / baseline['expanded'], 3))
            session.log(f'对照 A*：扩展 {baseline["expanded"]} 个节点')
        return _payload(session, stats, extra)


def reset(command):
    """POST /api/dstar/reset：销毁会话，释放内存。"""
    session_id = command.get('session_id')
    with _LOCK:
        existed = _SESSIONS.pop(session_id, None) is not None
    return dict(removed=existed, session_id=session_id)


# ---------------------------------------------------------------- 路由分发
def handle_get(url, workspace=None):
    """server.py 在 url.path 命中 /api/dstar/ 时调用。"""
    from urllib.parse import parse_qs

    query = {key: value[0] for key, value in parse_qs(url.query).items()}
    if url.path == '/api/dstar/scene':
        return scene(query, workspace)
    if url.path == '/api/dstar/maps':
        return maps(workspace)
    if url.path == '/api/dstar/state':
        with _LOCK:
            return dict(sessions=[dict(id=item.id, name=item.name, steps=item.steps,
                                       replans=item.planner.replans,
                                       expanded=item.planner.expansions)
                                  for item in _SESSIONS.values()])
    raise KeyError('未知的 D* Lite 接口')


def handle_post(path, command, workspace=None):
    if path == '/api/dstar/plan':
        return plan(command, workspace)
    if path == '/api/dstar/update':
        return update(command, workspace)
    if path == '/api/dstar/reset':
        return reset(command)
    raise KeyError('未知的 D* Lite 接口')


def clear_sessions():
    """测试用：清空会话表，避免用例之间互相影响。"""
    with _LOCK:
        _SESSIONS.clear()
