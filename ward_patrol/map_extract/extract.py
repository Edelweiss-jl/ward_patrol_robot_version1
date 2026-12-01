"""传统几何法从病房平面图提取墙线、床位与大件家具，生成草案地图。

坐标约定与编辑器一致：楼层 x∈[-W/2, W/2]、y∈[-H/2, H/2]，y 轴向上；
图片左上角对应世界坐标 (-W/2, H/2)，按图片宽高等比换算成米。
"""
from io import BytesIO
import base64
import cv2
import numpy as np
from PIL import Image

from ward_patrol.maps.geometry import blank_map
from ward_patrol.detect.bridge import detections_to_objects
from ward_patrol.map_extract.repair import repair_document

MAX_SIDE = 1200
GRAY_THRESHOLD = 190
WALL_ROW_RATIO = 0.30      # 一行深色占比超过该值，视为水平墙线所在行
WALL_COL_RATIO = 0.30      # 一列深色占比超过该值，视为垂直墙线所在列
BAND_GAP = 3               # 像素，相邻线带允许的间断间隔
MIN_SEG_FRAC = 0.035       # 最短线段占图宽（高）的比例
WALL_THICK_MIN, WALL_THICK_MAX = 0.12, 0.25
DOOR_MIN_M, DOOR_MAX_M = 0.7, 1.6     # 墙线上缺口落在该宽度区间内视为门洞，超过则算墙断开
DOOR_WIDTH_MIN, DOOR_WIDTH_MAX = 0.8, 1.5
MIN_OBJ_AREA = 0.25        # 小于该面积（平方米）的块视为文字/小图标忽略
SOLID_FILL = 0.60          # 外接矩形内填充率高于该值视为实心填充（电梯井/楼梯/隔间），不当家具
MAX_OBJ_FRAME = 0.35       # 单块占图面积超过该比例视为图框，忽略
DEFAULT_WIDTH_M = 20.0


def decode_data_url(data_url):
    """解码 data:image/...;base64,.... 形式的图片，返回原始字节。"""
    if not isinstance(data_url, str) or ',' not in data_url:
        raise ValueError('图片数据无效，请重新选择平面图')
    try:
        return base64.b64decode(data_url.partition(',')[2], validate=True)
    except ValueError as exc:
        raise ValueError('图片编码无法解析，请上传 PNG/JPG 平面图') from exc


def _load_rgb(data):
    img = Image.open(BytesIO(data)).convert('RGB')
    w, h = img.size
    if max(w, h) > MAX_SIDE:
        factor = MAX_SIDE / max(w, h)
        img = img.resize((max(1, round(w * factor)), max(1, round(h * factor))))
    return np.asarray(img)


def _preprocess(rgb):
    """二值化：排除红色标注/标题，按内容包围盒裁掉外围白边。

    返回 (dark, rgb_cropped)；dark 为 0/1 线条掩码，rgb_cropped 与 dark 同尺寸，
    作为底图存回地图，保证提取坐标与背景对齐。
    """
    gray = np.asarray(Image.fromarray(rgb).convert('L'))
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    red = (r > 100) & (r - g > 30) & (r - b > 30)
    dark = ((gray < GRAY_THRESHOLD) & (~red)).astype(np.uint8)
    dark = _strip_banner(dark)
    rows = np.where(dark.any(axis=1))[0]
    cols = np.where(dark.any(axis=0))[0]
    if len(rows) == 0:
        return dark, rgb
    pad = 4
    r0 = max(0, rows.min() - pad)
    r1 = min(dark.shape[0] - 1, rows.max() + pad)
    c0 = max(0, cols.min() - pad)
    c1 = min(dark.shape[1] - 1, cols.max() + pad)
    return dark[r0:r1 + 1, c0:c1 + 1], rgb[r0:r1 + 1, c0:c1 + 1]


def _strip_banner(dark):
    """剥离与主体之间有空白间隔的底部标题/图框横幅（如图纸底部红色标题行）。"""
    row_ratio = dark.mean(axis=1)
    bands = _clusters(row_ratio > 0.005, 8)
    if len(bands) <= 1:
        return dark
    lo, hi = bands[-1]
    prev_lo, prev_hi = bands[-2]
    if lo - prev_hi > 12 and (hi - lo) < dark.shape[0] * 0.12:
        return dark[:prev_hi + 1]
    return dark


def _clusters(mask, gap):
    """把一维布尔序列聚成连续区间 [(lo, hi), ...]，相邻间隔不超过 gap 时合并。"""
    idx = np.where(mask)[0]
    if len(idx) == 0:
        return []
    groups = []
    start = prev = int(idx[0])
    for value in idx[1:]:
        value = int(value)
        if value - prev <= gap:
            prev = value
        else:
            groups.append((start, prev))
            start = prev = value
    groups.append((start, prev))
    return groups


def _group_wall_segments(segments, max_gap_px, scale):
    """同一墙带上的深色段按间隔分组：间隔 ≤ max_gap_px 并入同一墙（中间缺口记为候选门洞），否则视为墙断开。

    返回 [dict(lo, hi, gaps=[(g0, g1), ...])]，gaps 为缺口像素区间。
    """
    groups = []
    for lo, hi in segments:
        if not groups:
            groups.append(dict(lo=lo, hi=hi, gaps=[]))
            continue
        prev = groups[-1]
        prev_hi = prev['hi']
        gap = lo - prev_hi - 1
        if gap <= max_gap_px:
            prev['hi'] = hi
            if gap * scale >= DOOR_MIN_M:
                prev['gaps'].append((prev_hi + 1, lo - 1))
        else:
            groups.append(dict(lo=lo, hi=hi, gaps=[]))
    return groups


def _horizontal_walls(dark, scale, width_m, height_m, used):
    h, w = dark.shape
    row_ratio = dark.mean(axis=1)
    min_seg = max(18, w * MIN_SEG_FRAC)
    max_gap_px = DOOR_MAX_M / scale
    walls, doors = [], []
    for r0, r1 in _clusters(row_ratio > WALL_ROW_RATIO, BAND_GAP):
        band = dark[r0:r1 + 1]
        col_ratio = band.mean(axis=0)
        segs = [(a, b) for a, b in _clusters(col_ratio > 0.25, BAND_GAP) if b - a + 1 >= min_seg]
        if not segs:
            continue
        thick = min(WALL_THICK_MAX, max(WALL_THICK_MIN, (r1 - r0 + 1) * scale))
        rr = (r0 + r1) / 2
        for group in _group_wall_segments(segs, max_gap_px, scale):
            wall_id = f'wall-h{len(walls) + 1}'
            cx = (group['lo'] + group['hi']) / 2
            length = (group['hi'] - group['lo'] + 1) * scale
            x = -width_m / 2 + cx * scale
            y = height_m / 2 - rr * scale
            walls.append(dict(id=wall_id, kind='wall', name=f'水平墙 {len(walls) + 1}',
                              x=round(x, 3), y=round(y, 3), width=round(length, 3),
                              height=round(thick, 3), rotation=0))
            used[r0:r1 + 1, group['lo']:group['hi'] + 1] = 1
            for g0, g1 in group['gaps']:
                door_w = min(DOOR_WIDTH_MAX, max(DOOR_WIDTH_MIN, (g1 - g0 + 1) * scale))
                dc = (g0 + g1) / 2
                doors.append(dict(id=f'{wall_id}-door-{len(doors) + 1}', kind='door', name=f'门 {len(doors) + 1}',
                                  x=round(-width_m / 2 + dc * scale, 3), y=round(y, 3),
                                  width=round(door_w, 3), height=round(thick, 3),
                                  rotation=0, wall_id=wall_id))
    return walls, doors


def _vertical_walls(dark, scale, width_m, height_m, used):
    h, w = dark.shape
    col_ratio = dark.mean(axis=0)
    min_seg = max(18, h * MIN_SEG_FRAC)
    max_gap_px = DOOR_MAX_M / scale
    walls, doors = [], []
    for c0, c1 in _clusters(col_ratio > WALL_COL_RATIO, BAND_GAP):
        band = dark[:, c0:c1 + 1]
        row_ratio = band.mean(axis=1)
        segs = [(a, b) for a, b in _clusters(row_ratio > 0.25, BAND_GAP) if b - a + 1 >= min_seg]
        if not segs:
            continue
        thick = min(WALL_THICK_MAX, max(WALL_THICK_MIN, (c1 - c0 + 1) * scale))
        cc = (c0 + c1) / 2
        for group in _group_wall_segments(segs, max_gap_px, scale):
            wall_id = f'wall-v{len(walls) + 1}'
            rr = (group['lo'] + group['hi']) / 2
            length = (group['hi'] - group['lo'] + 1) * scale
            x = -width_m / 2 + cc * scale
            y = height_m / 2 - rr * scale
            walls.append(dict(id=wall_id, kind='wall', name=f'垂直墙 {len(walls) + 1}',
                              x=round(x, 3), y=round(y, 3), width=round(length, 3),
                              height=round(thick, 3), rotation=90))
            used[group['lo']:group['hi'] + 1, c0:c1 + 1] = 1
            for g0, g1 in group['gaps']:
                door_w = min(DOOR_WIDTH_MAX, max(DOOR_WIDTH_MIN, (g1 - g0 + 1) * scale))
                dr = (g0 + g1) / 2
                doors.append(dict(id=f'{wall_id}-door-{len(doors) + 1}', kind='door', name=f'门 {len(doors) + 1}',
                                  x=round(x, 3), y=round(height_m / 2 - dr * scale, 3),
                                  width=round(door_w, 3), height=round(thick, 3),
                                  rotation=90, wall_id=wall_id))
    return walls, doors


def _find_blocks(mask):
    """用外轮廓提取外接矩形块。

    返回 [dict(count, c0, c1, r0, r1)]，count 为轮廓面积（像素），供填充率过滤。
    注意：不做形态学闭运算，避免邻近的床、墙、家具被连成整块。
    """
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    blocks = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        # 统计外接矩形内实际深色像素数，避免空心轮廓的围合面积把填充率算虚高
        count = int(mask[y:y + h, x:x + w].sum())
        blocks.append(dict(count=max(1, count), c0=x, c1=x + w - 1, r0=y, r1=y + h - 1))
    return _dedupe_blocks(blocks)


def _dedupe_blocks(blocks):
    """同一空心矩形会被检出内、外两层轮廓；中心重合、尺寸相近的重复块只保留外轮廓。"""
    kept = []
    for b in sorted(blocks, key=lambda x: -(x['c1'] - x['c0']) * (x['r1'] - x['r0'])):
        bx = (b['c0'] + b['c1']) / 2
        by = (b['r0'] + b['r1']) / 2
        bw = b['c1'] - b['c0']
        bh = b['r1'] - b['r0']
        duplicate = False
        for k in kept:
            kx = (k['c0'] + k['c1']) / 2
            ky = (k['r0'] + k['r1']) / 2
            kw = k['c1'] - k['c0']
            kh = k['r1'] - k['r0']
            if abs(bx - kx) <= max(bw, kw) * 0.15 and abs(by - ky) <= max(bh, kh) * 0.15 \
                    and abs(bw - kw) <= kw * 0.3 and abs(bh - kh) <= kh * 0.3:
                duplicate = True
                break
        if not duplicate:
            kept.append(b)
    return kept


def _floor_outline(dark, scale, width_m, height_m):
    """从墙体掩码提取建筑外墙闭合轮廓，换算成世界坐标顶点；失败返回 None。

    闭运算+膨胀把外墙线条连成主体区域，取面积最大的外轮廓并做多边形简化；
    外围轴线、尺寸标注若与主体断开，连通域面积小会被自动排除。
    """
    h_px, w_px = dark.shape
    mask = dark.copy()
    edge = int(0.03 * min(w_px, h_px))
    mask[:edge, :] = 0; mask[-edge:, :] = 0; mask[:, :edge] = 0; mask[:, -edge:] = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    closed = cv2.dilate(closed, kernel, iterations=1)
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    cnt = max(contours, key=cv2.contourArea)
    if cv2.contourArea(cnt) < 0.02 * w_px * h_px:
        return None
    perimeter = cv2.arcLength(cnt, True)
    approx = cv2.approxPolyDP(cnt, 0.015 * perimeter, True)
    if len(approx) < 3 or len(approx) > 16:
        return None
    pts = []
    for point in approx[:, 0, :]:
        cx, rr = int(point[0]), int(point[1])
        x = -width_m / 2 + cx * scale
        y = height_m / 2 - rr * scale
        pts.append([round(x, 3), round(y, 3)])
    return pts


def _classify(width_m, height_m):
    long_side, short_side = max(width_m, height_m), min(width_m, height_m)
    ratio = long_side / short_side if short_side > 1e-6 else 0
    if 0.8 <= short_side <= 1.3 and 1.6 <= long_side <= 2.5 and 1.5 <= ratio <= 2.4:
        return 'bed'
    if ratio >= 2.6 and short_side <= 0.7:
        return 'bench'
    if short_side <= 0.7 and long_side <= 1.4:
        return 'cabinet'
    return 'equipment'


def _components_to_objects(components, scale, width_m, height_m, dark_shape):
    h_px, w_px = dark_shape
    frame_area = w_px * h_px
    objects = []
    beds = []
    furniture = []
    for index, comp in enumerate(components, 1):
        c0, c1, r0, r1 = comp['c0'], comp['c1'], comp['r0'], comp['r1']
        width = (c1 - c0 + 1) * scale
        height = (r1 - r0 + 1) * scale
        area = width * height
        if area < MIN_OBJ_AREA:
            continue
        short_side = min(width, height)
        long_side = max(width, height)
        ratio = long_side / short_side if short_side > 1e-6 else 0
        if short_side < 0.25:
            continue
        fill = comp['count'] / max(1, (c1 - c0 + 1) * (r1 - r0 + 1))
        if fill > SOLID_FILL:
            continue
        if ratio > 5 and fill < 0.10:
            continue
        if comp['count'] / frame_area > MAX_OBJ_FRAME or width > 6 or height > 6:
            continue
        cx = -width_m / 2 + (c0 + c1) / 2 * scale
        cy = height_m / 2 - (r0 + r1) / 2 * scale
        # 中心收进楼层边界，避免校验判定越界
        cx = max(-width_m / 2 + width / 2 + 0.05, min(width_m / 2 - width / 2 - 0.05, cx))
        cy = max(-height_m / 2 + height / 2 + 0.05, min(height_m / 2 - height / 2 - 0.05, cy))
        kind = _classify(width, height)
        if kind == 'bed':
            rotation = 90 if width >= height else 0
            bed_id = f'bed-{len(beds) + 1}'
            objects.append(dict(id=bed_id, kind='bed', name=f'病床 {len(beds) + 1}',
                                x=round(cx, 3), y=round(cy, 3), width=round(min(width, 1.05), 3),
                                height=round(min(height, 2.1), 3), rotation=rotation, asset='bed'))
            # 床旁服务点放在床尾外侧
            if rotation == 0:
                sx, sy = cx, cy - height / 2 - 0.35
            else:
                sx, sy = cx - width / 2 - 0.35, cy
            objects.append(dict(id=bed_id + '-service', kind='service', name=f'病床 {len(beds) + 1} 床旁',
                                 x=round(sx, 3), y=round(sy, 3), width=0.25, height=0.25,
                                 bed_id=bed_id, auto_link=True))
            beds.append(bed_id)
        else:
            asset = kind
            objects.append(dict(id=f'fur-{len(furniture) + 1}', kind='furniture', asset=asset,
                                name={'bench': '长椅', 'cabinet': '柜', 'equipment': '家具设备'}.get(asset, '家具'),
                                x=round(cx, 3), y=round(cy, 3), width=round(width, 3),
                                height=round(height, 3), rotation=0))
            furniture.append(asset)
    return objects, beds, furniture


def extract_plan(data_url, name='平面图草案', width_m=None, detector=None):
    """从平面图 dataURL 生成草案地图 document。

    detector 可选：传入 ward_patrol.detect.infer.Detector 实例时，在传统几何法
    结果之外追加深度学习检测到的物件。返回 (document, stats)；stats 含识别到的
    墙、床、家具数量与人工校核提示。
    """
    data = decode_data_url(data_url)
    rgb = _load_rgb(data)
    dark, rgb_crop = _preprocess(rgb)
    h_px, w_px = dark.shape
    width_m = float(width_m) if width_m and width_m > 0 else DEFAULT_WIDTH_M
    scale = width_m / w_px
    height_m = width_m * h_px / w_px

    buf = BytesIO()
    Image.fromarray(rgb_crop).save(buf, format='JPEG', quality=88)
    background_url = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()

    used = np.zeros_like(dark)
    h_walls, h_doors = _horizontal_walls(dark, scale, width_m, height_m, used)
    v_walls, v_doors = _vertical_walls(dark, scale, width_m, height_m, used)
    walls = h_walls + v_walls
    doors = h_doors + v_doors

    remain = dark.copy()
    remain[used == 1] = 0
    components = _find_blocks(remain)
    objects, beds, furniture = _components_to_objects(components, scale, width_m, height_m, dark.shape)

    detect_objects = []
    detected = 0
    avg_conf = None
    if detector is not None:
        detections = detector.infer(rgb_crop)
        detect_objects = detections_to_objects(detections, scale, width_m, height_m)
        detected = len(detect_objects)
        if detect_objects:
            avg_conf = round(sum(o['conf'] for o in detect_objects) / detected, 3)

    document = blank_map(name)
    floor = document['floors'][0]
    floor.update(width=round(width_m, 3), height=round(height_m, 3), area_defined=True)
    # 外墙多边形轮廓（outline）本地 CV 暂不自动挂载：从带图框/轴线的 CAD 线稿提取外墙
    # 容易内收，把贴外墙中心线误判到轮廓外导致无法保存；多边形形状由 VLM 角点识别或
    # 人工描边写入。本地链路只按裁剪后内容的外接矩形自适应尺寸。
    floor['background'] = dict(data=background_url, width_m=round(width_m, 3),
                               x=-round(width_m, 3) / 2, y=round(height_m, 3) / 2)
    floor['objects'] = walls + doors + objects + detect_objects
    document, repair_report = repair_document(document)
    floor = document['floors'][0]

    def _count(kind):
        return sum(1 for o in floor['objects'] if o.get('kind') == kind)

    stats = dict(walls=_count('wall'), doors=_count('door'), beds=_count('bed'),
                 furniture=_count('furniture'), detected=detected, avg_det_conf=avg_conf,
                 repair=repair_report,
                 note='草案为自动识别结果：门洞位置、小件家具和房间分隔请在编辑器中校核补全。')
    return document, stats


def plan_bounds(data_url, width_m=None):
    """按平面图有效内容的最远边缘规划贴合的地面尺寸与轮廓。

    复用预处理裁掉外围白边与标题带，返回裁剪后的底图、按裁剪图宽高比推算的
    地面宽高（米）以及可选外墙多边形轮廓。没有真实比例尺时，长边按基准米数
    估算比例，绝对米数可在编辑器里两点标定后再校正；轮廓提取失败时返回
    outline=None，前端退化为贴合内容比例的矩形地面。
    """
    data = decode_data_url(data_url)
    rgb = _load_rgb(data)
    dark, rgb_crop = _preprocess(rgb)
    h_px, w_px = dark.shape
    if w_px <= 0 or h_px <= 0 or dark.sum() <= 0:
        raise ValueError('图片中未识别到平面图线条，请换一张清晰的线稿')
    width_m = float(width_m) if width_m and width_m > 0 else DEFAULT_WIDTH_M
    scale = width_m / w_px
    height_m = width_m * h_px / w_px

    buf = BytesIO()
    Image.fromarray(rgb_crop).save(buf, format='JPEG', quality=88)
    background_url = 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()

    outline = _floor_outline(dark, scale, width_m, height_m)
    return dict(
        background=dict(data=background_url, width_m=round(width_m, 3),
                        x=-round(width_m, 3) / 2, y=round(height_m, 3) / 2),
        width_m=round(width_m, 3),
        height_m=round(height_m, 3),
        outline=outline,
        image_w=int(w_px),
        image_h=int(h_px),
    )
