"""病区物件检测：类别清单、合成数据集、YOLO 训练与推理。"""
from ward_patrol.detect.categories import (
    DETECT_CATEGORIES, CATEGORY_KEYS, KEY_TO_INDEX, INDEX_TO_KEY,
    KEY_TO_CATEGORY, KEY_TO_KIND,
)

__all__ = [
    'DETECT_CATEGORIES', 'CATEGORY_KEYS', 'KEY_TO_INDEX', 'INDEX_TO_KEY',
    'KEY_TO_CATEGORY', 'KEY_TO_KIND',
]
