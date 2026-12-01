"""检测模型推理：读图返回像素框 + 类别 + 置信度。

这里只做视觉检测，坐标仍是像素 xyxy；像素到地图米制坐标的换算由提取/
接口层结合楼层尺寸完成，与传统几何法的结果合并后再上墙。
"""
from __future__ import annotations

from pathlib import Path

from ward_patrol.detect.categories import INDEX_TO_KEY, KEY_TO_KIND


class Detector:
    def __init__(self, weights: str | Path, conf: float = 0.25, iou: float = 0.5):
        from ultralytics import YOLO

        if not Path(weights).is_file():
            raise FileNotFoundError(f'检测模型权重不存在：{weights}')
        self.model = YOLO(str(weights))
        self.conf = conf
        self.iou = iou

    def infer(self, image) -> list[dict]:
        """对单张图推理，返回 [{asset, kind, x1,y1,x2,y2, conf}]（像素坐标）。"""
        results = self.model.predict(
            source=image, conf=self.conf, iou=self.iou,
            device='cpu', verbose=False,
        )
        detections: list[dict] = []
        for result in results:
            for box in result.boxes:
                cls = int(box.cls[0])
                key = INDEX_TO_KEY.get(cls)
                if key is None:
                    continue
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                detections.append(dict(
                    asset=key,
                    kind=KEY_TO_KIND.get(key, 'furniture'),
                    x1=float(x1), y1=float(y1), x2=float(x2), y2=float(y2),
                    conf=float(box.conf[0]),
                ))
        return detections
