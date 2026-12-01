"""检测框 → 地图对象换算：坐标、尺寸、朝向、边界裁剪与小框剔除。"""
import unittest

from ward_patrol.detect.bridge import detections_to_objects


def _det(x1, y1, x2, y2, asset='cabinet', conf=0.8, kind='furniture'):
    return dict(asset=asset, kind=kind, x1=x1, y1=y1, x2=x2, y2=y2, conf=conf)


class DetectBridgeTests(unittest.TestCase):
    WIDTH_M, HEIGHT_M = 20.0, 15.0
    W_PX, H_PX = 800, 600
    SCALE = WIDTH_M / W_PX

    def test_center_size_and_rotation(self):
        # 横放方框：中心 (-5, 2.5)，5×5，rotation 0。
        objs = detections_to_objects(
            [_det(100, 100, 300, 300, asset='bed', kind='bed')],
            self.SCALE, self.WIDTH_M, self.HEIGHT_M)
        self.assertEqual(len(objs), 1)
        o = objs[0]
        self.assertEqual(o['x'], -5.0)
        self.assertEqual(o['y'], 2.5)
        self.assertEqual(o['width'], 5.0)
        self.assertEqual(o['height'], 5.0)
        self.assertEqual(o['rotation'], 0)
        self.assertEqual(o['kind'], 'bed')
        self.assertEqual(o['conf'], 0.8)

    def test_vertical_box_rotates(self):
        objs = detections_to_objects([_det(100, 100, 150, 300)],
                                     self.SCALE, self.WIDTH_M, self.HEIGHT_M)
        o = objs[0]
        self.assertEqual(o['rotation'], 90)
        self.assertEqual(o['width'], 1.25)
        self.assertEqual(o['height'], 5.0)

    def test_tiny_boxes_dropped(self):
        objs = detections_to_objects([_det(100, 100, 101, 101)],
                                     self.SCALE, self.WIDTH_M, self.HEIGHT_M)
        self.assertEqual(objs, [])

    def test_center_clamped_into_bounds(self):
        # 贴左边界外的框，中心被收进楼层内。
        objs = detections_to_objects([_det(-50, 100, 50, 200)],
                                     self.SCALE, self.WIDTH_M, self.HEIGHT_M)
        o = objs[0]
        self.assertGreaterEqual(o['x'], -self.WIDTH_M / 2 + o['width'] / 2 + 0.05)
        self.assertLessEqual(o['x'], self.WIDTH_M / 2 - o['width'] / 2 - 0.05)


if __name__ == '__main__':
    unittest.main()
