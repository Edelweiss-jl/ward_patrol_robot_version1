"""仿真闭环：D* Lite 是否真的接管了 PyBullet 车辆的动态重规划。

与 ``test_dstar_nav.py`` 的分工：那边验证纯几何/算法，这边验证"车真的开过去了"。
用例会跑完整仿真（无头 PyBullet、固定种子），因此比算法测试慢。
"""
from tempfile import TemporaryDirectory
import unittest

from ward_patrol.maps.geometry import DEFAULT_MODELS, Planner, blank_map
from ward_patrol.runtime.editable import EditableRuntime


def two_door_document():
    """12×12 房间，中间一道隔墙留左右两扇门；北侧有一张床与四个服务点。"""
    document = blank_map('双门动态避障')
    floor = document['floors'][0]
    floor.update(width=12, height=12)
    floor['objects'] = [
        dict(id='W', kind='wall', x=0, y=0, width=12, height=.2, rotation=0),
        dict(id='D1', kind='door', wall_id='W', x=-3, y=0, width=1.4, height=.2, rotation=0),
        dict(id='D2', kind='door', wall_id='W', x=3, y=0, width=1.4, height=.2, rotation=0),
        dict(id='B', kind='bed', x=0, y=4.6, width=1, height=1.6, rotation=0),
    ]
    for index, x in enumerate((-4, -2, 2, 4)):
        floor['objects'] += [
            dict(id=f'P{index}', kind='parking', x=x, y=-3, width=.2, height=.2, rotation=0),
            dict(id=f'S{index}', kind='service', bed_id='B', x=x, y=3, width=.2, height=.2, rotation=0),
        ]
    document['version'] = 1
    return document


def fleet():
    return [dict(id='R1', model_id='small', floor_id='F1', pose=[-4, -3, 90],
                 parking_id='P0', enabled=True)]


class DStarRuntimeTests(unittest.TestCase):
    def run_scenario(self, body, steps):
        """起一次仿真跑指定流程；临时目录在运行时就关掉之后再删。"""
        with TemporaryDirectory() as root:
            core = EditableRuntime(two_door_document(), DEFAULT_MODELS, fleet(),
                                   output=root, local_sampling=True)
            try:
                return body(core, steps)
            finally:
                core.close()

    def test_warmup_keeps_dispatched_path_untouched(self):
        """预热只建 D* Lite 状态，不改写下发给车辆的 A* 路径。

        首次路由必须与调度估算一致：电梯进出、窄通道让行、回充对接都依赖
        原路径的形状与路点数，擅自替换会改变这些联锁的时序（实测会把
        "三车共用一趟电梯"拆成两趟）。
        """
        def body(core, _):
            robot = core.by_robot['R1']
            visit = core.add_task('S3', service='dwell', duration=.1)
            for _ in range(120):
                core.advance()
                if robot.path:
                    break
            self.assertTrue(robot.path, '分发后应当已有执行路径')
            expected = Planner(core.floors['F1'], DEFAULT_MODELS[0]).route((-4., -3.), (4., 3.))['path']
            normalise = lambda path: [[round(float(x), 4), round(float(y), 4)] for x, y in path]
            # 车辆可能已经走掉一步，剩下的路径必须是 A* 折线的尾部——即没被替换
            self.assertEqual(normalise(robot.path), normalise(expected[-len(robot.path):]))
            metrics = core.dstar_metrics['R1']
            self.assertGreaterEqual(metrics['legs'], 1)  # 但 D* Lite 已经预热好
            self.assertEqual(metrics['rebuilds'], 1)
            self.assertGreater(metrics['expansions'], 0)
            self.assertEqual(robot.task_id, visit.task_id)   # 任务已交给这台车
            self.assertNotEqual(visit.status, 'completed')
        self.run_scenario(body, 0)

    def test_cart_before_door_replans_incrementally_and_arrives(self):
        """推车堵住当前门洞：增量重规划、改走另一扇门、任务仍然完成。"""
        def body(core, steps):
            robot = core.by_robot['R1']
            visit = core.add_task('S3', service='dwell', duration=.1)
            for step in range(steps):
                core.advance()
                if step == 1:
                    # 上帝视角：把推车放在"车辆当前路线要过的门"后面 1 m 处
                    path = robot.path or []
                    door = -3. if (len(path) > 1 and path[1][0] < 0) else 3.
                    core.perception_command(dict(action='set_obstacle', id='cart-1', kind='cart',
                                                 floor_id='F1', x=door, y=1.))
                if visit.status == 'completed':
                    break
            self.assertEqual(visit.status, 'completed', '遇到动态障碍后仍须完成巡查任务')
            metrics = core.dstar_metrics['R1']
            self.assertGreaterEqual(metrics['replans'], 1, '应当发生增量重规划')
            self.assertEqual(metrics['fallbacks'], 0, '本场景不应回退 A*')
            self.assertEqual(metrics['rebuilds'], 1, '障碍变化不该重建 D* Lite 实例')
            replanned = [event for event in core.events if event['event'] == 'route_replanned']
            self.assertIn('dstar_lite', [event.get('planner') for event in replanned])
            self.assertEqual(core.perception_metrics['R1']['contact_steps'], 0, '不能撞上推车')
            # 快照要能带出指标，工作台面板才显示得出来
            self.assertIn('dstar_metrics', core.snapshot())
        self.run_scenario(body, 4000)

    def test_keeps_waiting_when_dstar_cannot_route(self):
        """两扇门都堵死：D* Lite 如实报不可达，车辆在隔墙南侧等待，不硬闯。"""
        def body(core, steps):
            robot = core.by_robot['R1']
            visit = core.add_task('S3', service='dwell', duration=.1)
            for step in range(steps):
                core.advance()
                if step == 1:
                    for index, door in enumerate((-3., 3.)):
                        core.perception_command(dict(action='set_obstacle', id=f'cart-{index}',
                                                     kind='cart', floor_id='F1', x=door, y=1.))
            self.assertNotEqual(visit.status, 'completed')
            self.assertEqual(core.perception_metrics['R1']['contact_steps'], 0, '不能穿过障碍')
            self.assertLess(robot.xy[1], .8, '车辆应停在隔墙南侧等待通行')
        self.run_scenario(body, 900)


if __name__ == '__main__':
    unittest.main()
