"""底图边界规划：按平面图有效内容的最远边缘裁剪白边并推算贴合的地面尺寸。"""
import base64
import io
import unittest

from PIL import Image, ImageDraw

from ward_patrol.map_extract.extract import plan_bounds


def _plan_with_margin():
    # 800×600 画布，方形线框偏在中间，四周留明显白边
    img = Image.new('RGB', (800, 600), 'white')
    draw = ImageDraw.Draw(img)
    draw.rectangle([250, 100, 550, 400], outline='black', width=6)
    draw.line([250, 250, 550, 250], fill='black', width=4)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()


class PlanBoundsTests(unittest.TestCase):
    def test_crops_margin_and_fits_content_ratio(self):
        bounds = plan_bounds(_plan_with_margin(), width_m=20)
        self.assertEqual(bounds['width_m'], 20)
        # 裁掉了四周白边
        self.assertLess(bounds['image_w'], 800)
        self.assertLess(bounds['image_h'], 600)
        # 内容接近方形，地面高宽比应接近 1；整图比例为 0.75，证明按内容而非整图定尺寸
        ratio = bounds['height_m'] / bounds['width_m']
        self.assertGreater(ratio, 0.9)
        self.assertTrue(bounds['background']['data'].startswith('data:image/jpeg;base64,'))
        self.assertTrue(bounds['outline'] is None or len(bounds['outline']) >= 3)

    def test_blank_image_raises(self):
        img = Image.new('RGB', (400, 300), 'white')
        buf = io.BytesIO()
        img.save(buf, format='PNG')
        url = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
        with self.assertRaises(ValueError):
            plan_bounds(url)


if __name__ == '__main__':
    unittest.main()
