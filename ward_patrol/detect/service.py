"""后端检测服务：惰性加载 YOLO 检测器，供 Web 接口复用同一个实例。

权重缺失或深度学习依赖未安装时，服务自动降级为不可用，提取接口退回传统
几何法，不报错中断。
"""
from __future__ import annotations

from pathlib import Path

DEFAULT_WEIGHTS = Path(__file__).resolve().parents[2] / 'models' / 'detect' / 'baseline.pt'


class DetectService:
    def __init__(self, weights: str | Path = DEFAULT_WEIGHTS, conf: float = 0.25):
        self._weights = Path(weights)
        self._conf = conf
        self._detector = None
        self._failed = False

    @property
    def available(self) -> bool:
        """权重文件是否存在（能否加载）。"""
        return self._weights.is_file()

    def detector(self):
        """返回已加载的检测器；加载失败或无权重时返回 None。"""
        if self._detector is None and not self._failed and self.available:
            try:
                from ward_patrol.detect.infer import Detector
                self._detector = Detector(self._weights, conf=self._conf)
            except Exception:
                self._failed = True
                self._detector = None
        return self._detector


# 进程内单例，避免每次请求重复加载权重。
_service: DetectService | None = None


def get_detect_service() -> DetectService:
    global _service
    if _service is None:
        _service = DetectService()
    return _service
