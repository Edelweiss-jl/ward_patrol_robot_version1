"""检测结果与传统几何草案之间的换算桥接。

Detector 返回的是像素 xyxy 框；这里按平面图米制比例换算成地图对象，
坐标约定与 map_extract.extract 一致：楼层 x∈[-W/2,W/2]、y∈[-H/2,H/2]，
图片左上角对应 (-W/2, H/2)。
"""
from __future__ import annotations

from ward_patrol.detect.categories import KEY_TO_CATEGORY

# 类别 key -> 中文展示名，缺省用类别名。
_DISPLAY = {
    'bed': '病床', 'cabinet': '床头柜', 'medicine': '药品柜', 'desk': '诊疗桌',
    'chair': '座椅', 'bench': '候诊长椅', 'equipment': '医疗设备', 'sink': '洗手台',
    'locker': '储物柜', 'trolley': '治疗车', 'dining': '餐桌', 'toilet': '马桶',
    'shower': '淋浴间', 'waste': '污物桶', 'fridge': '配餐冰箱', 'nurse_station': '医护站',
}


def detections_to_objects(detections: list[dict], scale: float, width_m: float,
                          height_m: float, id_prefix: str = 'det') -> list[dict]:
    """像素检测框 -> 地图对象列表。

    scale = width_m / 图宽像素；返回对象含 conf 字段记录检测置信度。
    """
    objects: list[dict] = []
    for index, det in enumerate(detections, 1):
        w = (det['x2'] - det['x1']) * scale
        h = (det['y2'] - det['y1']) * scale
        if w <= 0.05 or h <= 0.05:
            continue
        cx = -width_m / 2 + (det['x1'] + det['x2']) / 2 * scale
        cy = height_m / 2 - (det['y1'] + det['y2']) / 2 * scale
        # 中心收进楼层边界，避免校验判定越界。
        cx = max(-width_m / 2 + w / 2 + 0.05, min(width_m / 2 - w / 2 - 0.05, cx))
        cy = max(-height_m / 2 + h / 2 + 0.05, min(height_m / 2 - h / 2 - 0.05, cy))
        asset = det['asset']
        rotation = 90 if w < h else 0
        category = KEY_TO_CATEGORY.get(asset, {})
        objects.append(dict(
            id=f'{id_prefix}-{index}',
            kind=det.get('kind', 'furniture'),
            asset=asset,
            name=_DISPLAY.get(asset, category.get('name', '家具')),
            x=round(cx, 3), y=round(cy, 3),
            width=round(w, 3), height=round(h, 3), rotation=rotation,
            conf=round(float(det.get('conf', 0.0)), 3),
        ))
    return objects
