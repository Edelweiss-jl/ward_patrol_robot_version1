"""国内视觉模型(VLM)云端适配器：归一化 JSON -> 草案地图映射，以及密钥缺失守卫。"""
import base64
import os
import unittest
from unittest import mock

from ward_patrol.map_extract.vlm import (
    vlm_json_to_document, extract_plan_vlm, VLMError, _parse_json, _map_asset,
)


def _mock_payload():
    return {
        'walls': [
            {'x1': 0.1, 'y1': 0.1, 'x2': 0.9, 'y2': 0.1},
            {'x1': 0.1, 'y1': 0.1, 'x2': 0.1, 'y2': 0.9},
        ],
        'doors': [
            {'wall': 0, 'x': 0.5, 'y': 0.1, 'width': 0.9},
        ],
        'furniture': [
            {'kind': 'bed', 'x': 0.5, 'y': 0.5, 'w': 0.05, 'h': 0.12, 'rotation': 0},
            {'kind': 'chair', 'x': 0.8, 'y': 0.8, 'rotation': 90},
        ],
    }


class VlmJsonToDocumentTests(unittest.TestCase):
    def test_coordinates_converted_and_classified(self):
        # 图片 1000x800，楼层宽 20m → 高 16m；归一化坐标换算到楼层中心坐标系。
        document, stats = vlm_json_to_document(
            _mock_payload(), '测试 VLM', background_url='data:image/jpeg;base64,xxx',
            width_m=20.0, image_w=1000, image_h=800)
        floor = document['floors'][0]
        self.assertAlmostEqual(floor['width'], 20.0, delta=0.05)
        self.assertAlmostEqual(floor['height'], 16.0, delta=0.05)

        by_id = {obj['id']: obj for obj in floor['objects']}
        w1 = by_id['wall-vlm-1']
        w2 = by_id['wall-vlm-2']
        self.assertEqual(w1['rotation'], 0)
        self.assertEqual(w2['rotation'], 90)
        self.assertAlmostEqual(w1['x'], 0.0, places=2)
        self.assertAlmostEqual(w1['y'], 6.4, places=2)
        self.assertAlmostEqual(w2['x'], -8.0, places=2)
        self.assertAlmostEqual(w2['y'], 0.0, places=2)

        door = by_id['door-vlm-1']
        self.assertEqual(door['wall_id'], 'wall-vlm-1')
        self.assertAlmostEqual(door['x'], 0.0, places=2)
        self.assertAlmostEqual(door['y'], 6.4, places=2)

        bed = by_id['bed-vlm-1']
        self.assertEqual(bed['kind'], 'bed')
        self.assertEqual(bed['asset'], 'bed')
        self.assertAlmostEqual(bed['x'], 0.0, places=2)
        self.assertAlmostEqual(bed['y'], 0.0, places=2)
        self.assertAlmostEqual(bed['width'], 1.05, delta=0.05)
        self.assertAlmostEqual(bed['height'], 2.1, delta=0.05)

        service = by_id['bed-vlm-1-service']
        self.assertEqual(service['kind'], 'service')
        self.assertEqual(service['bed_id'], bed['id'])

        chair = by_id['fur-vlm-2']
        self.assertEqual(chair['kind'], 'furniture')
        self.assertEqual(chair['asset'], 'chair')

        self.assertEqual(stats['source'], 'vlm')
        self.assertEqual(stats['walls'], 2)
        self.assertEqual(stats['beds'], 1)
        self.assertEqual(stats['furniture'], 1)
        self.assertTrue(floor['background']['data'].startswith('data:image/'))

    def test_outline_converted_to_world_coords(self):
        payload = _mock_payload()
        payload['outline'] = [
            {'x': 0.1, 'y': 0.1}, {'x': 0.9, 'y': 0.1},
            {'x': 0.9, 'y': 0.9}, {'x': 0.1, 'y': 0.9},
        ]
        document, _ = vlm_json_to_document(
            payload, '轮廓', background_url=None,
            width_m=20.0, image_w=1000, image_h=800)
        outline = document['floors'][0]['outline']
        self.assertEqual(len(outline), 4)
        self.assertAlmostEqual(outline[0][0], -8.0, places=2)
        self.assertAlmostEqual(outline[0][1], 6.4, places=2)
        self.assertAlmostEqual(outline[1][0], 8.0, places=2)
        self.assertAlmostEqual(outline[2][1], -6.4, places=2)

    def test_invalid_outline_falls_back_to_rectangle(self):
        payload = _mock_payload()
        payload['outline'] = [{'x': 0.2, 'y': 0.2}]  # 点数不足
        document, _ = vlm_json_to_document(
            payload, '轮廓', background_url=None,
            width_m=20.0, image_w=1000, image_h=800)
        self.assertNotIn('outline', document['floors'][0])

    def test_asset_alias_mapping(self):
        self.assertEqual(_map_asset('护士站'), 'nurse_station')
        self.assertEqual(_map_asset('nightstand'), 'cabinet')
        self.assertEqual(_map_asset('未知杂物'), 'equipment')

    def test_parse_json_strips_fence_and_prose(self):
        text = '好的，结果如下：\n```json\n{"walls": [], "furniture": []}\n```\n以上。'
        payload = _parse_json(text)
        self.assertEqual(payload, {'walls': [], 'furniture': []})

    def test_parse_json_rejects_non_json(self):
        with self.assertRaises(VLMError):
            _parse_json('模型没有返回任何结构。')

    def test_missing_key_raises(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('VLM_API_KEY', None)
            blob = base64.b64encode(b'ABC').decode()
            with self.assertRaises(VLMError):
                extract_plan_vlm('data:image/jpeg;base64,' + blob)


if __name__ == '__main__':
    unittest.main()
