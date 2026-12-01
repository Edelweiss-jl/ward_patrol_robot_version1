"""行人自主移动 + 车辆卡死脱困的行为测试。

对应两条现场问题：
1. 行人只给初始位置就应该自己走（原来必须有终点，否则站着不动）；
2. 车贴着障碍一步都走不动时不能"状态=行驶中、速度=0"地空转下去，
   要么退开重规划，要么如实报告等待。
"""
from copy import deepcopy
from tempfile import TemporaryDirectory
import math
import unittest

from ward_patrol.maps.geometry import DEFAULT_MODELS, Planner, blank_map
from ward_patrol.runtime.editable import EditableRuntime


def box(identity, kind, x, y, width, height):
    return dict(id=identity, kind=kind, x=x, y=y, width=width, height=height)


def room(objects=(), start=(-4, 0), goal=(4, 0)):
    document = blank_map()
    document['version'] = 1
    document['floors'][0]['objects'] = [box('P', 'parking', *start, .3, .3),
                                        box('S', 'service', *goal, .3, .3), *objects]
    return document


def corridor():
    """1.2 m 宽的东西走廊：推车横在中间时整车过不去。"""
    return room([box('W1', 'wall', 0, .65, 20, .2),
                 box('W2', 'wall', 0, -.65, 20, .2)])


def fleet():
    return [dict(id='R1', floor_id='F1', model_id='small', pose=[-4, 0, 0], parking_id='P')]


class PedestrianTests(unittest.TestCase):
    def build(self, root, document):
        return EditableRuntime(document, deepcopy(DEFAULT_MODELS), fleet(), output=root)

    def test_person_walks_on_its_own_without_target(self):
        """只给初始位置：行人应该自己走起来，并且留在可通行区域内。"""
        with TemporaryDirectory() as root:
            core = self.build(root, room())
            try:
                core.perception_command(dict(action='set_obstacle', id='walker', kind='person',
                                             floor_id='F1', x=0., y=0.))
                person = core.scene_obstacles['walker']
                self.assertTrue(person['wander'], '只给位置时行人应默认自主移动')
                trail = [person['xy']]
                rooms = core.people_planner('F1')
                for _ in range(900):
                    core.advance()
                    trail.append(person['xy'])
                    self.assertTrue(rooms.free(person['xy']), '行人不能走到墙里或家具上')
                walked = sum(math.dist(a, b) for a, b in zip(trail, trail[1:]))
                self.assertGreater(walked, 1.5, '行人应当真的走了一段路')
                self.assertGreater(math.dist(trail[0], trail[-1]), .2, '行人不该原地不动')
                # 徘徊不能越走越远：始终围绕初始位置
                self.assertLess(max(math.dist(trail[0], point) for point in trail), 4.)
            finally:
                core.close()

    def test_person_with_explicit_target_still_finishes_there(self):
        """显式给了终点的行人仍旧按剧本走完就停（老行为保持兼容）。"""
        with TemporaryDirectory() as root:
            core = self.build(root, room())
            try:
                core.perception_command(dict(action='set_obstacle', id='walker', kind='person',
                                             floor_id='F1', x=-.5, y=-1.6, target=[-.5, 1.6]))
                person = core.scene_obstacles['walker']
                self.assertFalse(person['wander'])
                for _ in range(600):
                    core.advance()
                self.assertAlmostEqual(person['xy'][0], -.5, places=3)
                self.assertAlmostEqual(person['xy'][1], 1.6, places=3)
                self.assertIsNone(person['target'])
            finally:
                core.close()

    def test_person_turns_autonomous_when_scripted_goal_is_blocked(self):
        """给的终点在墙另一边时，行人不会傻站着，会转为自主移动。"""
        with TemporaryDirectory() as root:
            core = self.build(root, room([box('W', 'wall', 0, 0, .2, 6)]))
            try:
                core.perception_command(dict(action='set_obstacle', id='walker', kind='person',
                                             floor_id='F1', x=-2., y=0., target=[2., 0.]))
                person = core.scene_obstacles['walker']
                for _ in range(300):
                    core.advance()
                self.assertTrue(person['wander'], '被墙挡住后应转为自主移动')
                self.assertLess(person['xy'][0], 0., '不能穿墙')
            finally:
                core.close()


class StuckEscapeTests(unittest.TestCase):
    def test_blocked_robot_backs_off_and_finishes(self):
        """正面被推车顶住：先处置（推车/退让）再绕行，任务仍然完成且零接触。"""
        with TemporaryDirectory() as root:
            core = EditableRuntime(room(), deepcopy(DEFAULT_MODELS), fleet(), output=root)
            try:
                robot = core.by_robot['R1']
                core.submit(dict(action='upsert_obstacle', floor_id='F1', id='cart', kind='cart', x=0., y=0.))
                task = core.add_task('S', service='dwell', duration=0)
                for _ in range(3600):
                    core.advance()
                    if task.status == 'completed':
                        break
                self.assertEqual(task.status, 'completed')
                handled = core.perception_metrics['R1']['escapes'] + core.perception_metrics['R1']['pushed']
                self.assertGreaterEqual(handled, 1, '贴住障碍后应当推开车或退开重规划')
                self.assertEqual(core.perception_metrics['R1']['contact_steps'], 0)
                self.assertEqual(core.perception_metrics['R1']['truth_interventions'], 0)
                events = [event['event'] for event in core.events]
                self.assertTrue('escape_maneuver' in events or 'obstacle_pushed' in events)
            finally:
                core.close()

    def test_cart_is_pushed_aside_and_queue_resumes_from_breakpoint(self):
        """推车是可移动物体：机器人把它推到旁边，任务队列从断点继续、进度不丢。"""
        with TemporaryDirectory() as root:
            core = EditableRuntime(room(), deepcopy(DEFAULT_MODELS), fleet(), output=root)
            try:
                core.submit(dict(action='upsert_obstacle', floor_id='F1', id='cart', kind='cart', x=0., y=0.))
                task = core.add_task('S', service='dwell', duration=0)
                for _ in range(3600):
                    core.advance()
                    if task.status == 'completed':
                        break
                cart = core.scene_obstacles['cart']
                self.assertGreater(math.dist(cart['xy'], (0., 0.)), .3, '推车应当被挪开')
                events = [event['event'] for event in core.events]
                self.assertIn('obstacle_pushed', events)
                self.assertIn('task_interrupted', events)
                self.assertIn('task_resumed', events)
                self.assertIsNone(core.lidars['R1'].interrupted_task, '恢复后不应再挂着中断标记')
                self.assertEqual(task.task_id, core.tasks[-1].task_id, '任务队列顺序没有被改动')
            finally:
                core.close()

    def test_road_closure_is_reported_unresolvable(self):
        """管理封路是固定障碍：搬不动也谈不动，只能如实报告"无法处理、等待解除"。"""
        with TemporaryDirectory() as root:
            core = EditableRuntime(corridor(), deepcopy(DEFAULT_MODELS), fleet(), output=root)
            try:
                robot = core.by_robot['R1']
                task = core.add_task('S', service='dwell', duration=0)
                for _ in range(120):        # 先让车正常上路
                    core.advance()
                core.submit(dict(action='set_road_closure', id='closed', floor_id='F1', x=0., y=0.,
                                 width=.5, height=1.4))
                for _ in range(2400):
                    core.advance()
                self.assertNotEqual(task.status, 'completed')
                events = [event['event'] for event in core.events]
                self.assertIn('obstacle_unresolvable', events, '封路要如实报告不可处置')
                self.assertEqual(robot.status, 'waiting')
                self.assertIn('等待', core.wait_reasons.get(task.task_id, ''))
            finally:
                core.close()

    def test_fully_blocked_corridor_reports_waiting_not_endless_spin(self):
        """走廊被彻底堵死：如实变成"等待"，不再保持"行驶中 + 速度 0"的空转。"""
        with TemporaryDirectory() as root:
            core = EditableRuntime(corridor(), deepcopy(DEFAULT_MODELS), fleet(), output=root)
            try:
                robot = core.by_robot['R1']
                core.submit(dict(action='upsert_obstacle', floor_id='F1', id='cart', kind='cart', x=0., y=0.))
                task = core.add_task('S', service='dwell', duration=0)
                stalled = longest = 0
                for _ in range(2400):
                    core.advance()
                    if robot.status == 'moving' and core.velocities['R1'] <= .01:
                        stalled += 1
                        longest = max(longest, stalled)
                    else:
                        stalled = 0
                self.assertNotEqual(task.status, 'completed')
                self.assertEqual(robot.status, 'waiting', '堵死时应显示等待而不是行驶中')
                self.assertIn('等待', core.wait_reasons.get(task.task_id, ''))
                self.assertLess(longest, 180, '不允许长时间停在"行驶中但没速度"的状态')
                self.assertEqual(core.perception_metrics['R1']['contact_steps'], 0)
                # 障碍移走后要能自己恢复
                core.submit(dict(action='remove_obstacle', id='cart'))
                for _ in range(2400):
                    core.advance()
                    if task.status == 'completed':
                        break
                self.assertEqual(task.status, 'completed', '通路恢复后应自动继续')
            finally:
                core.close()


if __name__ == '__main__':
    unittest.main()
