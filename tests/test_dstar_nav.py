"""D* Lite 与执行路径衔接层（``ward_patrol.runtime.dstar_nav``）的单元测试。

只覆盖纯几何/算法部分，不启动 PyBullet，因此可以单独快速回归。
真实仿真闭环的用例在 ``test_dstar_runtime.py``。
"""
import math
import unittest

from ward_patrol.maps.geometry import DEFAULT_MODELS, Planner, blank_map
from ward_patrol.runtime.dstar_nav import DStarNavigator


def two_door_floor(door_width=1.4):
    """12×12 的房间，中间一道隔墙，留左右两扇门（x=-3 与 x=3）。"""
    document = blank_map('双门')
    floor = document['floors'][0]
    floor.update(width=12, height=12)
    floor['objects'] = [
        dict(id='W', kind='wall', x=0, y=0, width=12, height=.2, rotation=0),
        dict(id='D1', kind='door', wall_id='W', x=-3, y=0, width=door_width, height=.2, rotation=0),
        dict(id='D2', kind='door', wall_id='W', x=3, y=0, width=door_width, height=.2, rotation=0),
        dict(id='B', kind='bed', x=0, y=4.6, width=1, height=1.6, rotation=0),
    ]
    for index, x in enumerate((-4, -2, 2, 4)):
        floor['objects'] += [
            dict(id=f'P{index}', kind='parking', x=x, y=-3, width=.2, height=.2, rotation=0),
            dict(id=f'S{index}', kind='service', bed_id='B', x=x, y=3, width=.2, height=.2, rotation=0),
        ]
    return floor


def safe(planner, path):
    return all(planner.segment(first, second) for first, second in zip(path, path[1:]))


def door_crossing(path):
    """路径穿过 y=0 那道隔墙时的 x 坐标（没有穿过返回 None）。"""
    for first, second in zip(path, path[1:]):
        if (first[1] - .0) * (second[1] - .0) <= 0 and abs(first[1] - second[1]) > 1e-9:
            t = (0. - first[1]) / (second[1] - first[1])
            return first[0] + (second[0] - first[0]) * t
    return None


class DStarNavigatorTests(unittest.TestCase):
    def setUp(self):
        self.floor = two_door_floor()
        self.model = DEFAULT_MODELS[0]
        self.planner = Planner(self.floor, self.model)
        self.nav = DStarNavigator(self.floor, self.model)
        self.start = (-4., -3.)
        self.goal = (4., 3.)

    def test_grid_covers_floor_and_inflates_obstacles(self):
        nav = self.nav
        self.assertEqual((nav.grid.cols, nav.grid.rows), (60, 60))
        self.assertAlmostEqual(nav.resolution, .2)
        # 车身半径 0.37 m，0.2 m 栅格 → 观测格要膨胀 2 格
        self.assertEqual(nav.dilation, 2)
        # 墙两侧各 0.37 m 内必须是障碍，否则路径会贴墙
        self.assertTrue(nav.grid.is_blocked(nav.grid.cell_at(0., .3)))
        self.assertFalse(nav.grid.is_blocked(nav.grid.cell_at(0., -3.)))

    def test_path_keeps_exact_endpoints(self):
        """首点必须是车当前坐标、末点必须是目标点。

        末点若换成格子中心（差 0.1 m），仿真的 ``dist < .01`` 到达判定永远不成立，
        任务会卡在"差一点到"。这是这一层最容易写错的约定。
        """
        result = self.nav.route(self.start, self.goal, self.planner)
        self.assertEqual(result['path'][0], [round(v, 4) for v in self.start])
        self.assertEqual(result['path'][-1], [round(v, 4) for v in self.goal])
        self.assertTrue(safe(self.planner, result['path']))

    def test_path_avoids_walls(self):
        result = self.nav.route(self.start, self.goal, self.planner)
        path = result['path']
        for first, second in zip(path, path[1:]):
            for step in range(1, 11):          # 沿线采样，确认没有穿墙
                t = step / 10
                x = first[0] + (second[0] - first[0]) * t
                y = first[1] + (second[1] - first[1]) * t
                if abs(y) < .12:
                    # 穿墙的线段必须落在某个门洞里
                    self.assertTrue(any(abs(x - door) < .7 for door in (-3., 3.)),
                                    f'线段 {(first, second)} 在 x={x:.2f} 处穿墙')

    def test_blocked_door_reroutes_and_stays_incremental(self):
        first = self.nav.route(self.start, self.goal, self.planner)
        door = -3. if door_crossing(first['path']) < 0 else 3.
        # 在"当前路线用的那扇门"两侧各放几格障碍（等价于雷达看到的推车）
        obstacles = [(door + dx, dy) for dx in (-.2, 0., .2) for dy in (-.4, -.2, 0., .2, .4)]
        result = self.nav.route(self.start, self.goal, self.planner, obstacles)
        self.assertTrue(result['path'], result['reason'])
        self.assertTrue(safe(self.planner, result['path']))
        # 必须改走另一扇门
        other = 3. if door < 0 else -3.
        crossing = door_crossing(result['path'])
        self.assertIsNotNone(crossing)
        self.assertLess(abs(crossing - other), 1., f'没有改走另一扇门：{result["path"]}')
        # 换终点才会重建实例；这里只是障碍变化，实例必须复用
        self.assertEqual(result['stats']['new_leg'], False)
        self.assertEqual(self.nav.metrics['rebuilds'], 1)
        self.assertLess(result['stats']['expanded'], self.nav.metrics['last_rebuild_expanded'])

    def test_removing_obstacles_restores_path(self):
        self.nav.route(self.start, self.goal, self.planner)
        obstacles = [(-3., 0.), (-3., .2), (-3., -.2)]
        blocked = self.nav.route(self.start, self.goal, self.planner, obstacles)
        self.assertTrue(blocked['path'])
        self.assertGreater(blocked['stats']['dynamic_cells'], 0)
        cleared = self.nav.route(self.start, self.goal, self.planner, ())
        self.assertEqual(cleared['stats']['dynamic_cells'], 0)
        # 障碍撤掉后栅格必须真的恢复，不能留下"幽灵障碍"
        self.assertFalse(self.nav.grid.is_blocked(self.nav.grid.cell_at(-3., 0.)))

    def test_unreachable_returns_empty_path(self):
        # 两扇门都堵死
        obstacles = [(-3., 0.), (3., 0.), (-3., .2), (3., .2), (-3., -.2), (3., -.2)]
        result = self.nav.route(self.start, self.goal, self.planner, obstacles)
        self.assertEqual(result['path'], [])
        self.assertIn('不连通', result['reason'])
        self.assertGreater(self.nav.metrics['fallbacks'], 0)

    def test_observed_cells_dilate_by_vehicle_radius(self):
        cells = self.nav.obstacle_cells([(0., -4.)])
        self.assertEqual(len(cells), 25)      # 5×5：雷达看到的表面格 + 2 格膨胀

    def test_advance_between_cells_costs_no_expansion(self):
        first = self.nav.route(self.start, self.goal, self.planner)
        waypoint = first['path'][1]
        moved = self.nav.route(waypoint, self.goal, self.planner)
        self.assertEqual(moved['stats']['expanded'], 0, '只是前进了几格，不应该再扩展节点')
        self.assertTrue(moved['path'])

    def test_approach_snaps_to_reachable_free_cell(self):
        """服务点常常紧贴床位：点位自由，但它所在格子的"格心"落在膨胀区里。

        这时必须吸附到最近的"车开得进去"的格子，而不是直接判定不可达。
        """
        document = blank_map('贴床服务点')
        floor = document['floors'][0]
        floor.update(width=12, height=12)
        floor['objects'] = [
            dict(id='B', kind='bed', x=0, y=5., width=2., height=2., rotation=0),
            dict(id='S', kind='service', bed_id='B', x=0, y=3.62, width=.2, height=.2, rotation=0),
        ]
        planner, nav = Planner(floor, self.model), DStarNavigator(floor, self.model)
        point = (0., 3.62)
        self.assertTrue(planner.free(point), '服务点本身必须可停车')
        cell = nav.grid.cell_at(*point)
        self.assertTrue(nav.grid.is_blocked(cell), '这一格的中心应当落在膨胀区里')

        snapped = nav._approach(point, planner)
        self.assertIsNotNone(snapped)
        self.assertFalse(nav.grid.is_blocked(snapped))
        self.assertTrue(planner.segment(point, nav.grid.world(snapped)))
        self.assertNotEqual(snapped, cell)

        result = nav.route((-4., -3.), point, planner)
        self.assertTrue(result['path'], result['reason'])
        self.assertEqual(result['path'][-1], [0., 3.62], '末点仍须是精确服务点，不能是格心')
        self.assertTrue(safe(planner, result['path']))

    def test_metrics_are_reported(self):
        self.nav.route(self.start, self.goal, self.planner)
        self.assertEqual(self.nav.metrics['legs'], 1)
        self.assertEqual(self.nav.metrics['rebuilds'], 1)
        self.assertGreater(self.nav.metrics['expansions'], 0)
        self.assertGreater(self.nav.metrics['path_len'], 1)
        snapshot = self.nav.snapshot()
        self.assertEqual(snapshot['floor_id'], 'F1')
        self.assertEqual(snapshot['resolution'], .2)
        self.assertEqual(snapshot['dilation'], 2)


class DStarNavigatorLargeModelTests(unittest.TestCase):
    def test_wide_vehicle_keeps_more_distance(self):
        """大车膨胀半径更大，同一张图上的自由空间必须更少。"""
        floor = two_door_floor()
        small = DStarNavigator(floor, DEFAULT_MODELS[0])
        large = DStarNavigator(floor, DEFAULT_MODELS[1])
        free = lambda nav: sum(1 for row in nav.grid.cells for value in row if not value)
        self.assertLess(free(large), free(small))
        self.assertGreater(large.radius, small.radius)
        # 1.4 m 的门大车过不去：必须如实报不可达，而不是硬挤
        result = large.route((-4., -3.), (4., 3.), Planner(floor, DEFAULT_MODELS[1]))
        self.assertEqual(result['path'], [])


if __name__ == '__main__':
    unittest.main()
