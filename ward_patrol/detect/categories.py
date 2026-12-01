"""检测模型的类别清单，与 Web 物件目录（furnishing.js catalogItems）对齐。

墙、门、停车位、服务点、电梯等走传统几何法提取；检测模型只认可移动的
家具与医疗设备。类别顺序即 YOLO 类别下标，改动顺序会使旧标注/模型失效，
新增类别一律追加到末尾。
"""

# key 与地图对象 asset 字段一致；w/h 为典型占地（米），color 用于合成图与 3D 配色。
DETECT_CATEGORIES = [
    dict(key='bed',          name='病床',     w=1.05, h=2.10, color='#75b4c1'),
    dict(key='cabinet',      name='床头柜',   w=0.50, h=0.50, color='#c29f78'),
    dict(key='medicine',     name='药品柜',   w=1.20, h=0.50, color='#8db7b1'),
    dict(key='desk',         name='诊疗桌',   w=1.50, h=0.80, color='#c7ac88'),
    dict(key='chair',        name='座椅',     w=0.55, h=0.55, color='#85a5c4'),
    dict(key='bench',        name='候诊长椅', w=1.80, h=0.65, color='#85a5c4'),
    dict(key='equipment',    name='医疗设备', w=0.65, h=0.65, color='#a4bbc3'),
    dict(key='sink',         name='洗手台',   w=0.80, h=0.60, color='#c7dce1'),
    dict(key='locker',       name='储物柜',   w=1.20, h=0.50, color='#b9a7c9'),
    dict(key='trolley',      name='治疗车',   w=0.60, h=0.45, color='#9fc6b2'),
    dict(key='dining',       name='餐桌',     w=1.40, h=0.80, color='#d9b98a'),
    dict(key='toilet',       name='马桶',     w=0.50, h=0.70, color='#e8eef2'),
    dict(key='shower',       name='淋浴间',   w=1.20, h=1.20, color='#bcd9e0'),
    dict(key='waste',        name='污物桶',   w=0.50, h=0.50, color='#8a8f7a'),
    dict(key='fridge',       name='配餐冰箱', w=0.70, h=0.60, color='#cdd6e8'),
    dict(key='nurse_station',name='医护站',   w=3.00, h=1.40, color='#78a998'),
]

CATEGORY_KEYS = [c['key'] for c in DETECT_CATEGORIES]
KEY_TO_INDEX = {key: index for index, key in enumerate(CATEGORY_KEYS)}
INDEX_TO_KEY = {index: key for key, index in KEY_TO_INDEX.items()}
KEY_TO_CATEGORY = {c['key']: c for c in DETECT_CATEGORIES}

# 检测结果回写地图时使用的物件 kind（与 geometry.KINDS 对齐）。
KEY_TO_KIND = {c['key']: ('bed' if c['key'] == 'bed' else 'furniture') for c in DETECT_CATEGORIES}
