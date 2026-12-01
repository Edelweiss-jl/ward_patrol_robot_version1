"""国内视觉大模型（VLM）云端平面图识别适配器（可选识别源）。

与 :mod:`sketch2space` 并列的另一条云端链路：把平面图图片发给国内多模态
大模型（默认火山方舟豆包视觉，OpenAI 兼容 Chat 接口），让模型按约定 JSON
schema 输出归一化坐标的墙线段、门与家具，再由后端换算成米制草案地图。

链路（一次 HTTP 调用，无需轮询）：
  1. 解码 dataURL 图片，读取像素宽高确定楼层宽高比
  2. 组装 OpenAI 兼容 ``chat/completions`` 请求（image_url + 文本指令）
  3. 解析返回文本中的 JSON，映射成项目 document

配置（从项目根 ``.env`` 或环境变量读取，标准库，不引入第三方 SDK）：
  - ``VLM_API_KEY``   必填，平台密钥（火山方舟 / 百炼均可）
  - ``VLM_BASE_URL``  可选，默认火山方舟 ``https://ark.cn-beijing.volces.com/api/v3``
  - ``VLM_MODEL``     可选，默认 ``doubao-seed-2-1-turbo-260628``

坐标约定：模型返回归一化坐标 ``nx, ny ∈ [0,1]``，nx 自左向右、ny 自上而下；
本项目楼层 x 向右、y 向上，原点在楼层中心。换算：
  x = (nx - 0.5) * 楼层宽,  y = (0.5 - ny) * 楼层高

注意：通用 VLM 不做工程级几何重建，墙体闭合、米制尺寸与床位朝向均为估算，
草案必须在编辑器中人工校核。未配置密钥或调用失败时抛 :class:`VLMError`，
由上层决定是否回退本地几何法。
"""
from __future__ import annotations

import base64
import http.client
import json
import math
import os
import re
import time
import uuid
from io import BytesIO
from pathlib import Path
from urllib import request, error

from PIL import Image

from ward_patrol.maps.geometry import blank_map
from ward_patrol.map_extract.repair import repair_document

DEFAULT_BASE_URL = 'https://ark.cn-beijing.volces.com/api/v3'
DEFAULT_MODEL = 'doubao-seed-2-1-turbo-260628'
DEFAULT_WIDTH_M = 20.0
REQUEST_TIMEOUT = 180


def _load_dotenv() -> None:
    """从项目根 `.env` 读取未显式设置的环境变量（标准库，不引入 dotenv 依赖）。"""
    env_file = Path(__file__).resolve().parents[2] / '.env'
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value = line.partition('=')
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


class VLMError(ValueError):
    """云端 VLM 识别调用或解析失败，消息面向用户可读。"""


def _config() -> tuple[str, str, str]:
    key = os.environ.get('VLM_API_KEY', '').strip()
    if not key:
        raise VLMError('未配置 VLM_API_KEY 环境变量，无法调用云端视觉模型；可改用本地几何法。')
    base = os.environ.get('VLM_BASE_URL', '').strip().rstrip('/') or DEFAULT_BASE_URL
    model = os.environ.get('VLM_MODEL', '').strip() or DEFAULT_MODEL
    return key, base, model


def _http_chat(key: str, base: str, model: str, data_url: str, prompt: str,
               timeout: int = REQUEST_TIMEOUT) -> str:
    url = base + '/chat/completions'
    body = {
        'model': model,
        'messages': [{
            'role': 'user',
            'content': [
                {'type': 'image_url', 'image_url': {'url': data_url}},
                {'type': 'text', 'text': prompt},
            ],
        }],
        'max_tokens': 16000,
        'temperature': 0.1,
        'thinking': {'type': 'disabled'},
    }
    headers = {
        'Authorization': f'Bearer {key}',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) ward-patrol-web/1.0',
    }
    req = request.Request(url, data=json.dumps(body).encode('utf-8'),
                          method='POST', headers=headers)
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode('utf-8'))
            choices = payload.get('choices') or []
            if not choices:
                raise VLMError('云端模型未返回结果，请稍后再试。')
            message = choices[0].get('message') or {}
            content = message.get('content')
            if isinstance(content, list):  # 个别实现把文本放在分块里
                content = ''.join(part.get('text', '') for part in content if isinstance(part, dict))
            if not isinstance(content, str) or not content.strip():
                raise VLMError('云端模型返回为空，请稍后再试。')
            return content
        except error.HTTPError as exc:
            detail = ''
            try:
                detail = json.loads(exc.read().decode('utf-8')).get('error', {}).get('message', '')
            except Exception:
                pass
            if exc.code == 401:
                raise VLMError('云端视觉模型密钥无效或已被吊销（401），请检查 VLM_API_KEY。') from exc
            if exc.code == 403:
                raise VLMError(f'云端视觉模型无权限或套餐不足（403）：{detail}') from exc
            if exc.code == 429 and attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            if exc.code == 429:
                raise VLMError('云端视觉模型触发限流（429），请稍后再试。') from exc
            raise VLMError(f'云端视觉模型请求失败（HTTP {exc.code}）：{detail}') from exc
        except (error.URLError, http.client.HTTPException, ConnectionError, OSError) as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            reason = getattr(exc, 'reason', None) or str(exc)
            raise VLMError(f'无法连接云端视觉模型：{reason}') from exc
    raise VLMError(f'无法连接云端视觉模型：{last_error or "未知错误"}')


def _split_data_url(data_url: str) -> tuple[bytes, str]:
    if not isinstance(data_url, str) or ',' not in data_url:
        raise VLMError('图片数据无效，请重新选择平面图。')
    header, encoded = data_url.split(',', 1)
    mime = 'image/jpeg'
    if ';' in header:
        mime = header.split(':', 1)[1].split(';', 1)[0] or mime
    try:
        blob = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise VLMError('图片编码无法解析，请重新选择平面图。') from exc
    return blob, mime


def _image_size(blob: bytes) -> tuple[int, int]:
    try:
        with Image.open(BytesIO(blob)) as img:
            return img.size
    except Exception as exc:
        raise VLMError('图片无法读取，请确认是有效的平面图图片。') from exc


# ---- 模型类别 -> 项目 asset 目录 -------------------------------------------

_ASSET_ALIASES = {
    'bed': 'bed', '病床': 'bed', '床': 'bed',
    'chair': 'chair', '座椅': 'chair', '椅子': 'chair',
    'bench': 'bench', 'sofa': 'bench', '长椅': 'bench', '沙发': 'bench', '候诊椅': 'bench',
    'desk': 'desk', 'table': 'desk', 'counter': 'desk', '桌': 'desk', '办公桌': 'desk', '诊疗桌': 'desk',
    'cabinet': 'cabinet', 'nightstand': 'cabinet', '床头柜': 'cabinet', '柜子': 'cabinet',
    'medicine': 'medicine', '药品柜': 'medicine', '药柜': 'medicine',
    'locker': 'locker', 'wardrobe': 'locker', '储物柜': 'locker', '更衣柜': 'locker',
    'sink': 'sink', '洗手台': 'sink', '水池': 'sink',
    'toilet': 'toilet', '马桶': 'toilet', '厕': 'toilet',
    'shower': 'shower', 'bathtub': 'shower', '淋浴': 'shower', '浴': 'shower',
    'fridge': 'fridge', 'refrigerator': 'fridge', '冰箱': 'fridge',
    'trolley': 'trolley', '治疗车': 'trolley', '推车': 'trolley',
    'dining': 'dining', '餐桌': 'dining',
    'waste': 'waste', '污物桶': 'waste', '垃圾桶': 'waste',
    'nurse_station': 'nurse_station', 'station': 'nurse_station',
    '护士站': 'nurse_station', '医护站': 'nurse_station', '护士台': 'nurse_station',
    'equipment': 'equipment', '设备': 'equipment', '医疗设备': 'equipment',
}
# 各类目典型占地（米），模型未给尺寸时兜底。
_ASSET_DEFAULT_SIZE = {
    'bed': (1.05, 2.1), 'chair': (0.55, 0.55), 'bench': (1.8, 0.65),
    'desk': (1.5, 0.8), 'cabinet': (0.5, 0.5), 'medicine': (1.2, 0.5),
    'locker': (1.2, 0.5), 'sink': (0.8, 0.6), 'toilet': (0.5, 0.7),
    'shower': (1.2, 1.2), 'fridge': (0.7, 0.6), 'trolley': (0.6, 0.45),
    'dining': (1.4, 0.8), 'waste': (0.5, 0.5), 'nurse_station': (3.0, 1.4),
    'equipment': (0.65, 0.65),
}
_ASSET_NAME = {
    'bed': '病床', 'chair': '座椅', 'bench': '长椅', 'desk': '诊疗桌',
    'cabinet': '柜', 'medicine': '药品柜', 'locker': '储物柜', 'sink': '洗手台',
    'toilet': '马桶', 'shower': '淋浴间', 'fridge': '配餐冰箱', 'trolley': '治疗车',
    'dining': '餐桌', 'waste': '污物桶', 'nurse_station': '医护站', 'equipment': '家具设备',
}


def _map_asset(kind_raw: str) -> str:
    key = (kind_raw or '').strip().lower()
    return _ASSET_ALIASES.get(key, _ASSET_ALIASES.get((kind_raw or '').strip(), 'equipment'))


def _clamp01(value: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, v))


def _parse_outline(raw, to_x, to_y):
    """解析外墙轮廓角点：归一化坐标转世界坐标；点数非法时返回 None。"""
    if not isinstance(raw, list):
        return None
    pts = []
    for p in raw:
        if not isinstance(p, dict) or p.get('x') is None or p.get('y') is None:
            continue
        pts.append([to_x(p['x']), to_y(p['y'])])
    if len(pts) < 3 or len(pts) > 16:
        return None
    # 去掉与上一点重合的角点，避免零边长
    cleaned = []
    for pt in pts:
        if not cleaned or math.hypot(pt[0] - cleaned[-1][0], pt[1] - cleaned[-1][1]) > 1e-3:
            cleaned.append(pt)
    if len(cleaned) >= 3 and math.hypot(cleaned[0][0] - cleaned[-1][0], cleaned[0][1] - cleaned[-1][1]) <= 1e-3:
        cleaned.pop()
    return cleaned if len(cleaned) >= 3 else None


def _parse_json(text: str) -> dict:
    """从模型返回文本中提取首个 JSON 对象，容忍 markdown 代码围栏与前后解释。"""
    text = text.strip()
    fence = re.search(r'```(?:json)?\s*(.*?)```', text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find('{'), text.rfind('}')
    if start == -1 or end == -1 or end <= start:
        raise VLMError('云端模型未按要求返回 JSON 结构，请在编辑器中改用本地几何法。')
    try:
        payload = json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise VLMError('云端返回的 JSON 无法解析，请稍后重试。') from exc
    if not isinstance(payload, dict):
        raise VLMError('云端返回结构不是对象，请稍后重试。')
    return payload


# ---- JSON -> 项目草案地图 --------------------------------------------------

def vlm_json_to_document(payload: dict, name: str, background_url: str | None,
                         width_m: float, image_w: int, image_h: int):
    """把 VLM 输出的归一化 JSON 转成项目 document，返回 (document, stats)。"""
    width_m = float(width_m) if width_m and width_m > 0 else DEFAULT_WIDTH_M
    height_m = width_m * (image_h / image_w) if image_w > 0 else DEFAULT_WIDTH_M * 0.8

    def to_x(nx: float) -> float:
        return round((_clamp01(nx) - 0.5) * width_m, 3)

    def to_y(ny: float) -> float:
        return round((0.5 - _clamp01(ny)) * height_m, 3)

    walls_raw = payload.get('walls') or []
    doors_raw = payload.get('doors') or []
    furniture_raw = payload.get('furniture') or []

    objects = []
    wall_by_index: dict[int, dict] = {}
    wall_count = bed_count = furniture_count = 0

    for index, w in enumerate(walls_raw):
        if not isinstance(w, dict):
            continue
        x1, y1 = w.get('x1', w.get('x')), w.get('y1', w.get('y'))
        x2, y2 = w.get('x2'), w.get('y2')
        if None in (x1, y1, x2, y2):
            continue
        wx1, wy1, wx2, wy2 = to_x(x1), to_y(y1), to_x(x2), to_y(y2)
        length = math.hypot(wx2 - wx1, wy2 - wy1)
        if length < 0.05:
            continue
        rotation = math.degrees(math.atan2(wy2 - wy1, wx2 - wx1)) % 180.0
        wall = dict(
            id=f'wall-vlm-{index + 1}', kind='wall', name=f'墙 {index + 1}',
            x=round((wx1 + wx2) / 2, 3), y=round((wy1 + wy2) / 2, 3),
            width=round(length, 3), height=0.15, rotation=round(rotation, 1),
        )
        objects.append(wall)
        wall_by_index[index] = wall
        wall_count += 1

    # 门：优先挂模型指定的墙下标，否则取距离最近的墙。
    for index, d in enumerate(doors_raw):
        if not isinstance(d, dict):
            continue
        dx, dy = to_x(d.get('x', 0.5)), to_y(d.get('y', 0.5))
        host = None
        ref = d.get('wall')
        if isinstance(ref, int) and ref in wall_by_index:
            host = wall_by_index[ref]
        else:
            host = min(wall_by_index.values(),
                       key=lambda w: math.hypot(w['x'] - dx, w['y'] - dy), default=None)
        if not host:
            continue
        objects.append(dict(
            id=f'door-vlm-{index + 1}', kind='door', name=f'门 {index + 1}',
            x=dx, y=dy, width=round(min(1.5, max(0.7, float(d.get('width') or 0.9))), 3),
            height=host['height'], rotation=host['rotation'], wall_id=host['id'],
        ))

    for index, f in enumerate(furniture_raw):
        if not isinstance(f, dict):
            continue
        pos_x, pos_y = f.get('x', 0.5), f.get('y', 0.5)
        asset = _map_asset(f.get('kind', ''))
        is_bed = asset == 'bed'
        default_w, default_h = _ASSET_DEFAULT_SIZE.get(asset, (0.65, 0.65))
        # 归一化框 w/h（0~1，相对楼层宽/高）；缺省或框过小时用典型占地。
        fw = f.get('w', f.get('width'))
        fh = f.get('h', f.get('height'))
        if is_bed:
            # 病床规格固定，模型给出的小框不可靠，直接用标准尺寸。
            width, height = default_w, default_h
        else:
            width = round(float(fw) * width_m, 3) if fw is not None else default_w
            height = round(float(fh) * height_m, 3) if fh is not None else default_h
            if width < 0.3:
                width = default_w
            if height < 0.3:
                height = default_h
            width = min(max(width, 0.2), 6.0)
            height = min(max(height, 0.2), 6.0)
        rotation = round(float(f.get('rotation') or 0.0) % 180.0, 1)
        entry = dict(
            id=f'bed-vlm-{index + 1}' if is_bed else f'fur-vlm-{index + 1}',
            kind='bed' if is_bed else 'furniture', asset=asset,
            name=_ASSET_NAME.get(asset, '家具'),
            x=to_x(pos_x), y=to_y(pos_y), width=round(width, 3), height=round(height, 3),
            rotation=rotation, origin='vlm',
        )
        objects.append(entry)
        if is_bed:
            bed_count += 1
            # 床尾外侧服务点，与本地几何法草案保持一致。
            sx, sy = entry['x'], entry['y'] - entry['height'] / 2 - 0.35
            objects.append(dict(
                id=entry['id'] + '-service', kind='service', name=f'{entry["name"]} {bed_count} 床旁',
                x=round(sx, 3), y=round(sy, 3), width=0.25, height=0.25,
                bed_id=entry['id'], auto_link=True, origin='vlm',
            ))
        else:
            furniture_count += 1

    document = blank_map(name)
    floor = document['floors'][0]
    floor.update(width=round(width_m, 3), height=round(height_m, 3), area_defined=True)
    outline = _parse_outline(payload.get('outline'), to_x, to_y)
    if outline:
        floor['outline'] = outline
    if background_url:
        floor['background'] = dict(data=background_url, width_m=round(width_m, 3),
                                   x=-round(width_m, 3) / 2, y=round(height_m, 3) / 2)
    floor['objects'] = objects
    document, repair_report = repair_document(document)
    floor = document['floors'][0]
    objects = floor['objects']

    def _count(kind):
        return sum(1 for o in objects if o.get('kind') == kind)

    stats = dict(walls=_count('wall'), doors=_count('door'), beds=_count('bed'),
                 furniture=_count('furniture'), detected=0, avg_det_conf=None,
                 source='vlm', repair=repair_report,
                 note='云端视觉模型估算草案：墙体闭合、门洞、家具类别与床位朝向请在编辑器中校核补全。')
    return document, stats


# ---- 云端流程编排 ---------------------------------------------------------

PROMPT_TEMPLATE = """你是医院病区平面图解析助手。请识别这张平面布置图，只输出一个 JSON 对象，不要输出任何解释、效果图描述或 Markdown 标题。

坐标约定：所有坐标用归一化数值，范围 0~1；x 自左向右，y 自上而下（左上角为 (0,0)，右下角为 (1,1)）。

JSON 结构如下：
{
  "outline": [{"x": 0.1, "y": 0.1}, {"x": 0.9, "y": 0.1}, {"x": 0.9, "y": 0.9}, {"x": 0.1, "y": 0.9}],
  "walls": [{"x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 0.0}],
  "doors": [{"wall": 0, "x": 0.5, "y": 0.1, "width": 0.9}],
  "furniture": [{"kind": "bed", "x": 0.5, "y": 0.5, "w": 0.05, "h": 0.12, "rotation": 0}]
}

字段说明：
- outline: 建筑外墙大线围成的外轮廓角点，沿外墙顺时针或逆时针依次给出，首尾自然闭合；只取最外侧墙体边线，不要把图框、轴线圆圈、尺寸标注线、文字引线算进去。外墙接近矩形给 4 个角，有局部凸出或内收时把对应转角也列出。
- walls: 墙体线段，x1/y1 为一端、x2/y2 为另一端；只画主要分隔墙和外墙，忽略图框、尺寸标注线和文字引线。
- doors: 门洞；wall 为所属墙在 walls 数组中的下标（从 0 开始）；x/y 为门洞中心；width 为门洞宽（米，0.7~1.5）。
- furniture: 可移动物件；kind 从下列取值：bed(病床)、chair(座椅)、bench(长椅/沙发)、desk(桌/台)、cabinet(床头柜/柜)、medicine(药品柜)、locker(储物柜)、sink(洗手台)、toilet(马桶)、shower(淋浴间)、fridge(冰箱)、trolley(治疗车/推车)、dining(餐桌)、waste(污物桶/垃圾桶)、nurse_station(护士站/医护台)、equipment(其他医疗设备)；x/y 为物件中心；w/h 为物件在图上占宽/占高的归一化比例；rotation 为朝向角度（0~180）。
- 只识别图中明确画出的物件；看不清或不确定的不要猜。电梯井、楼梯间、墙体实心块不要放进 furniture。
"""


def extract_plan_vlm(data_url: str, name: str = '云端视觉识别草案', *,
                     width_m: float | None = None, timeout: int = REQUEST_TIMEOUT):
    """调用国内视觉模型识别平面图，返回 (document, stats)。"""
    key, base, model = _config()
    blob, _mime = _split_data_url(data_url)
    image_w, image_h = _image_size(blob)

    # 模型偶发返回截断或夹带解释文字，解析失败时重发一次。
    payload: dict | None = None
    last_exc: VLMError | None = None
    for attempt in range(3):
        text = _http_chat(key, base, model, data_url, PROMPT_TEMPLATE, timeout=timeout)
        try:
            payload = _parse_json(text)
            break
        except VLMError as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    if payload is None:
        raise last_exc
    return vlm_json_to_document(payload, name, background_url=data_url,
                                width_m=width_m or DEFAULT_WIDTH_M,
                                image_w=image_w, image_h=image_h)
