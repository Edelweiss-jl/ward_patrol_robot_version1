"""平面图草案提取：合成平面图 → 墙/床/家具对象，校验草案地图结构有效。"""
import base64
import io
import unittest

from PIL import Image, ImageDraw

from ward_patrol.map_extract import extract_plan
from ward_patrol.maps.geometry import validate


def _synthetic_plan():
    img = Image.new('RGB', (800, 600), 'white')
    draw = ImageDraw.Draw(img)
    # 北墙留 40px（约 1.0 m）门洞缺口，其余外墙连续
    draw.line([20, 20, 380, 20], fill='black', width=6)
    draw.line([420, 20, 780, 20], fill='black', width=6)
    draw.line([20, 580, 780, 580], fill='black', width=6)
    draw.line([20, 20, 20, 580], fill='black', width=6)
    draw.line([780, 20, 780, 580], fill='black', width=6)
    draw.line([20, 300, 780, 300], fill='black', width=5)
    draw.line([280, 20, 280, 300], fill='black', width=5)
    draw.line([520, 300, 520, 580], fill='black', width=5)
    # 两张竖向床（约 1.05×2.1 m）
    draw.rectangle([120, 80, 162, 164], outline='black', width=4)
    draw.rectangle([360, 360, 402, 444], outline='black', width=4)
    # 家具方块
    draw.rectangle([600, 80, 650, 120], outline='black', width=4)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()


class PlanExtractTests(unittest.TestCase):
    def test_extract_walls_beds_and_furniture(self):
        document, stats = extract_plan(_synthetic_plan(), name='测试草案', width_m=20)
        self.assertGreaterEqual(stats['walls'], 4)
        self.assertEqual(stats['beds'], 2)
        self.assertGreaterEqual(stats['furniture'], 1)

        floor = document['floors'][0]
        by_kind = {}
        for obj in floor['objects']:
            by_kind[obj['kind']] = by_kind.get(obj['kind'], 0) + 1
        self.assertEqual(by_kind.get('bed'), 2)
        self.assertEqual(by_kind.get('service'), 2)
        self.assertGreaterEqual(by_kind.get('door', 0), 1)

        walls = {obj['id'] for obj in floor['objects'] if obj['kind'] == 'wall'}
        for door in (obj for obj in floor['objects'] if obj['kind'] == 'door'):
            self.assertIn(door['wall_id'], walls)

        beds = [obj for obj in floor['objects'] if obj['kind'] == 'bed']
        services = [obj for obj in floor['objects'] if obj['kind'] == 'service']
        bed_ids = {bed['id'] for bed in beds}
        for service in services:
            self.assertIn(service['bed_id'], bed_ids)

    def test_draft_is_valid_and_keeps_background(self):
        data_url = _synthetic_plan()
        document, _ = extract_plan(data_url, width_m=20)
        check = validate(document)
        self.assertTrue(check['valid'], msg=(check['structure'] + check['geometry']))
        self.assertTrue(document['floors'][0]['background']['data'].startswith('data:image/'))
        self.assertAlmostEqual(document['floors'][0]['height'], 15.0, delta=0.5)

    def test_rejects_bad_image_payload(self):
        with self.assertRaises(ValueError):
            extract_plan('not-a-data-url')


if __name__ == '__main__':
    unittest.main()
