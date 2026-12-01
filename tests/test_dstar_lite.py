"""D* Lite 动态避障路径规划：算法正确性、增量性与接口流程测试。

覆盖三层：
1. ``OccupancyGrid``  —— 栅格邻接、坐标换算、路径抽稀；
2. ``DStarLite``      —— 与 A* 对照最优性、障碍变化后的增量重规划、不可达；
3. ``dstar_api``      —— 网页接口协议，"机器人边走边发现障碍"的完整流程。

第 3 组用纯 Python 跑，不需要 PyBullet，也不需要启动 HTTP 服务。
"""
import json
import math
import random
import unittest

from ward_patrol.maps.templates import sensor_demo_map
from ward_patrol.planning.astar import astar_search
from ward_patrol.planning.dstar_lite import DStarLite
from ward_patrol.planning.grid_map import (DEMO_GOAL, DEMO_START, OccupancyGrid,
                                           demo_grid, grid_from_floor)
from ward_patrol_web import dstar_api


def _free_grid(rows, cols, blocks=(), resolution=.5):
    cells = [[0] * cols for _ in range(rows)]
    for row, col in blocks:
        cells[row][col] = 1
    return OccupancyGrid(cells, resolution, name='测试栅格')


def _assert_continuous(test, grid, path, start, goal):
    """路径必须首尾相接、每步相邻、且不穿过障碍。"""
    test.assertEqual(tuple(path[0][:2]), tuple(start))
    test.assertEqual(tuple(path[-1][:2]), tuple(goal))
    for first, second in zip(path, path[1:]):
        dr = abs(first[0] - second[0])
        dc = abs(first[1] - second[1])
        test.assertLessEqual(max(dr, dc), 1, f'路径出现跳格：{first} -> {second}')
        test.assertFalse(grid.is_blocked(tuple(second)), f'路径穿过障碍：{second}')


class GridTests(unittest.TestCase):
    def test_neighbors_skip_blocks_and_corner_cutting(self):
        # 中间一格 (2,2)，把东侧 (2,3) 设为障碍；东北斜走因贴墙角必须被禁止
        grid = _free_grid(5, 5, [(2, 3)])
        neighbors = dict(grid.neighbors((2, 2)))
        self.assertNotIn((2, 3), neighbors)
        self.assertNotIn((1, 3), neighbors)   # 斜穿墙角
        self.assertNotIn((3, 3), neighbors)
        self.assertIn((1, 2), neighbors)
        self.assertAlmostEqual(neighbors[(3, 2)], 1.0)
        self.assertAlmostEqual(neighbors[(3, 1)], math.sqrt(2))

    def test_world_cell_round_trip(self):
        grid = _free_grid(10, 12, resolution=.25, blocks=[])
        grid.origin = (-1.5, -2.0)
        for cell in [(0, 0), (4, 7), (9, 11)]:
            x, y = grid.world(cell)
            self.assertEqual(grid.cell_at(x, y), cell)

    def test_nearest_free_and_simplify(self):
        grid = _free_grid(6, 6, [(3, 3)])
        self.assertEqual(grid.nearest_free((3, 3)), (2, 3))
        straight = [(0, 0), (0, 1), (0, 2), (0, 3)]
        self.assertEqual(grid.simplify(straight), [(0, 0), (0, 3)])

    def test_floor_to_grid_marks_walls(self):
        grid = grid_from_floor(sensor_demo_map()['floors'][0], clearance=.4, resolution=.2)
        blocked = sum(sum(row) for row in grid.cells)
        self.assertGreater(blocked, 0, '墙体应当被栅格化成障碍')
        self.assertLess(blocked, grid.rows * grid.cols, '不能整张图都是障碍')
        # 通道中心必须是可通行的
        self.assertFalse(grid.is_blocked(grid.clip(grid.cell_at(0, 0))))


class DStarLiteTests(unittest.TestCase):
    def test_first_plan_matches_astar(self):
        grid = demo_grid()
        planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
        stats = planner.compute_shortest_path()
        path = planner.extract_path()
        baseline = astar_search(grid, DEMO_START, DEMO_GOAL)
        self.assertTrue(path)
        self.assertAlmostEqual(stats['path_cost'], baseline['cost'], places=6)
        _assert_continuous(self, grid, path, DEMO_START, DEMO_GOAL)

    def test_random_grids_match_astar(self):
        for seed in range(6):
            generator = random.Random(seed)
            cells = [[1 if generator.random() < .28 else 0 for _ in range(16)] for _ in range(16)]
            cells[0][0] = cells[15][15] = 0
            grid = OccupancyGrid(cells, .5)
            planner = DStarLite(grid, (0, 0), (15, 15))
            stats = planner.compute_shortest_path()
            baseline = astar_search(grid, (0, 0), (15, 15))
            if baseline['path']:
                self.assertTrue(planner.extract_path(), f'seed {seed}: A* 可达，D* Lite 也应可达')
                self.assertAlmostEqual(stats['path_cost'], baseline['cost'], places=6,
                                       msg=f'seed {seed}: 路径代价应与 A* 一致')
            else:
                self.assertEqual(planner.extract_path(), [], f'seed {seed}: 不可达时不应给出路径')

    def test_move_start_is_incremental(self):
        grid = demo_grid()
        planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
        first = planner.compute_shortest_path()
        path = planner.extract_path()
        initial_expansions = first['expanded']
        self.assertGreater(initial_expansions, 0)

        for _ in range(12):
            path = planner.extract_path()
            stats = planner.move_start(path[1])
            # 机器人只是沿已知路径前移，理论上不需要任何新扩展
            self.assertEqual(stats['expanded'], 0)
            self.assertEqual(planner.expansions, initial_expansions)
            path = planner.extract_path()
            self.assertTrue(path)
            self.assertEqual(tuple(path[0]), planner.start)

    def test_new_obstacle_triggers_incremental_update(self):
        grid = demo_grid()
        planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
        planner.compute_shortest_path()
        path = planner.extract_path()
        for _ in range(10):
            path = planner.extract_path()
            planner.move_start(path[1])

        target = planner.extract_path()[6]
        stats = planner.update_cells([target], True)
        new_path = planner.extract_path()
        baseline = astar_search(grid, planner.start, DEMO_GOAL)

        self.assertTrue(grid.is_blocked(target))
        self.assertTrue(new_path)
        self.assertNotIn(target, new_path)
        self.assertAlmostEqual(stats['path_cost'], baseline['cost'], places=6)
        # 增量重规划：扩展节点数应少于从起点重搜一遍 A*
        self.assertLess(stats['expanded'], baseline['expanded'])
        _assert_continuous(self, grid, new_path, planner.start, DEMO_GOAL)

    def test_unblocking_restores_shorter_path(self):
        grid = demo_grid()
        planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
        planner.compute_shortest_path()
        original = planner.last_stats['path_cost']
        door = [(row, 21) for row in range(19, 24)]      # 封死靠近起点一侧的门洞
        blocked_stats = planner.update_cells(door, True)
        self.assertGreater(blocked_stats['path_cost'], original - 1e-9)
        restored = planner.update_cells(door, False)
        self.assertAlmostEqual(restored['path_cost'], original, places=6)
        _assert_continuous(self, grid, planner.extract_path(), DEMO_START, DEMO_GOAL)

    def test_unreachable_returns_empty_path(self):
        grid = demo_grid()
        planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
        planner.compute_shortest_path()
        wall = [(row, 21) for row in range(1, grid.rows - 1)]
        stats = planner.update_cells(wall, True)
        self.assertEqual(planner.extract_path(), [])
        self.assertIn('不连通', stats['reason'])

    def test_goal_blocked_and_robot_cell_obstacle(self):
        grid = demo_grid()
        planner = DStarLite(grid, DEMO_START, DEMO_GOAL)
        planner.compute_shortest_path()
        with self.assertRaises(ValueError):
            planner.update_cells([DEMO_GOAL], True)
        # 障碍正好压在机器人脚下：忽略该格并给出提示，车辆仍可继续前进
        stats = planner.update_cells([DEMO_START], True)
        self.assertFalse(grid.is_blocked(DEMO_START))
        self.assertTrue(any('机器人所在格' in note for note in stats['warnings']))
        self.assertTrue(planner.extract_path())


class ApiFlowTests(unittest.TestCase):
    """模拟网页端：加载场景 → 规划 → 边走边发现障碍 → 到达终点。"""

    def setUp(self):
        dstar_api.clear_sessions()

    def tearDown(self):
        dstar_api.clear_sessions()

    def test_scene_demo(self):
        scene = dstar_api.scene(dict(kind='demo'))
        self.assertEqual(scene['kind'], 'demo')
        self.assertEqual(scene['map']['cols'], 64)
        self.assertTrue(scene['map']['rows'])
        self.assertEqual(scene['start'], list(DEMO_START))
        self.assertEqual(scene['goal'], list(DEMO_GOAL))

    def test_scene_from_map_document(self):
        scene = dstar_api.scene(dict(kind='map', map=sensor_demo_map(), resolution=.2,
                                     model_id='small'))
        self.assertEqual(scene['kind'], 'map')
        self.assertGreater(scene['clearance'], 0)
        grid = OccupancyGrid.from_json(scene['map'])
        self.assertTrue(grid.is_blocked((0, 0)), '地图外围应当是墙')
        for point in (scene['start'], scene['goal']):
            self.assertFalse(grid.is_blocked(tuple(point)))

    def test_walk_and_replan_until_goal(self):
        """核心场景：机器人沿路径前进，途中不断"发现"新障碍，最后到达终点。"""
        scene = dstar_api.scene(dict(kind='demo'))
        plan = dstar_api.plan(dict(map=scene['map'], start=scene['start'], goal=scene['goal']))
        self.assertTrue(plan['path'])
        grid = OccupancyGrid.from_json(scene['map'])
        session_id = plan['session_id']
        data = plan
        discovered = 0
        moves = 0

        for step in range(140):
            if data['reached']:
                break
            path = data['path']
            self.assertGreater(len(path), 1, '未到达却没有路径')
            self.assertFalse(grid.is_blocked(tuple(path[1])), '不能走进障碍格')

            # 每走 10 步，在机器人前方路径上"发现"一个新障碍（不看全图，只看眼前）
            obstacles = []
            ahead = [cell for cell in path[4:10]] if step and step % 10 == 0 else []
            if ahead:
                obstacles = [ahead[len(ahead) // 2]]
                for row, col in obstacles:
                    grid.set_blocked((row, col), True)
                    discovered += 1

            data = dstar_api.update(dict(session_id=session_id, robot=path[1],
                                         obstacles=obstacles, compare=True))
            moves += 1
            self.assertEqual(data['session_id'], session_id)
            json.dumps(data)  # 响应必须能被浏览器 JSON.parse
            self.assertIn('stats', data)

        self.assertTrue(data['reached'], f'模拟 {moves} 步仍未到达终点')
        self.assertGreaterEqual(discovered, 4, '应当至少发现若干新障碍')
        self.assertGreater(data['stats']['total_expanded'], 0)
        self.assertEqual(data['steps'], moves)

    def test_updates_report_baseline_and_saving(self):
        scene = dstar_api.scene(dict(kind='demo'))
        plan = dstar_api.plan(dict(map=scene['map'], start=scene['start'], goal=scene['goal']))
        path = plan['path']
        obstacle = path[8]
        data = dstar_api.update(dict(session_id=plan['session_id'], robot=path[1],
                                     obstacles=[obstacle], compare=True))
        self.assertIn('baseline', data)
        self.assertEqual(data['baseline']['name'], 'A*（全图重搜）')
        self.assertLessEqual(data['stats']['expanded'], data['baseline']['expanded'])
        self.assertAlmostEqual(data['saving'],
                               1 - data['stats']['expanded'] / data['baseline']['expanded'], places=3)

    def test_invalid_requests(self):
        with self.assertRaises(ValueError):
            dstar_api.update(dict(session_id='not-exist', robot=[0, 0]))
        scene = dstar_api.scene(dict(kind='demo'))
        with self.assertRaises(ValueError):
            dstar_api.plan(dict(map=scene['map'], start=[-5, 0], goal=scene['goal']))
        plan = dstar_api.plan(dict(map=scene['map'], start=scene['start'], goal=scene['goal']))
        with self.assertRaises(ValueError):
            dstar_api.update(dict(session_id=plan['session_id'], obstacles=[plan['goal']]))
        with self.assertRaises(ValueError):
            dstar_api.update(dict(session_id=plan['session_id'], robot=[999, 999]))
        self.assertTrue(dstar_api.reset(dict(session_id=plan['session_id']))['removed'])
        self.assertFalse(dstar_api.reset(dict(session_id=plan['session_id']))['removed'])

    def test_plan_from_grid_without_scene(self):
        """前端也可以自己传一张网格（不依赖地图库），接口同样可用。"""
        rows = ['111111', '100001', '101001', '100001', '111111']
        plan = dstar_api.plan(dict(map=dict(rows=rows, resolution=.5, origin=[0, 0]),
                                   start=[1, 1], goal=[3, 4]))
        self.assertTrue(plan['path'])
        grid = OccupancyGrid.from_json(dict(rows=rows, resolution=.5))
        baseline = astar_search(grid, (1, 1), (3, 4))
        self.assertAlmostEqual(plan['stats']['path_cost'], baseline['cost'], places=6)
        self.assertNotIn([2, 2], plan['path'])


if __name__ == '__main__':
    unittest.main()
