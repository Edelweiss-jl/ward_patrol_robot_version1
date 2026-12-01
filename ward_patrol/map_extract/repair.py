"""识别草案的纯几何后处理规整。

本地传统 CV 与云端 VLM 给出的草案普遍存在：物件压在墙上、床位互相重叠、
门洞挂错墙或同墙门洞重叠、内容挤在楼层中部、重复符号等问题。本模块不调用
网络，只依据楼层尺寸和既有几何关系做保守修复，尽量让草案通过基础几何校验、
物件排布不互相穿插。

注意：后处理只能规整位置与剔除明显错误件，无法补出漏识别的隔墙或床位；
房间级精度仍需在编辑器中人工校核。
"""
from __future__ import annotations

from copy import deepcopy
from math import cos, radians, sin

from ward_patrol.maps.geometry import local_point, rectangles_overlap

# 床之间最小净距（米）；家具之间最小净距
BED_MIN_GAP = 0.25
FURN_MIN_GAP = 0.15
# 物件离楼层边界预留边距
EDGE_MARGIN = 0.30
# 重复物件中心距离小于该值视为重复
DUP_DIST = 0.15
# 门挂墙后，墙厚方向允许的最大偏差（米），超过视为挂错墙
DOOR_ACROSS_TOL = 0.30


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _extent(obj: dict) -> tuple[float, float]:
    """返回物件在自身 x/y 轴上的半宽、半高（未计旋转包络，保守用轴对齐外接）。"""
    return obj.get('width', 0.4) / 2, obj.get('height', 0.4) / 2


def repair_document(document: dict) -> tuple[dict, dict]:
    """对草案文档逐楼层做后处理，返回 (修复后文档, 修复报告)。"""
    doc = deepcopy(document)
    report = dict(
        beds_spaced=0,
        pushed=0, dropped_furniture=0, dropped_beds=0, doors_kept=0, doors_dropped=0,
        duplicates=0,
    )
    for floor in doc.get('floors', []):
        _repair_floor(floor, report)
    return doc, report


def _repair_floor(floor: dict, report: dict) -> None:
    objects = floor.get('objects', [])
    if not objects:
        return
    width, height = floor.get('width', 20.0), floor.get('height', 16.0)

    walls = {o['id']: o for o in objects if o.get('kind') == 'wall'}
    beds = [o for o in objects if o.get('kind') == 'bed']
    furn = [o for o in objects if o.get('kind') == 'furniture']
    doors = [o for o in objects if o.get('kind') == 'door']
    services = [o for o in objects if o.get('kind') == 'service']

    # 1. 门：重新挂墙、投影到墙范围、剔除越界与同墙重叠门。
    kept_doors, dropped_doors = _repair_doors(doors, walls, width, height)
    report['doors_kept'] += len(kept_doors)
    report['doors_dropped'] += dropped_doors

    # 2. 床位成行去重叠规整，床旁服务点跟随移动。
    bed_moves = _space_beds(beds, width, height)
    report['beds_spaced'] += len(bed_moves)
    for service in services:
        move = bed_moves.get(service.get('bed_id'))
        if move:
            service['x'] += move[0]
            service['y'] += move[1]

    # 3. 家具与墙重叠：压墙的误检家具直接剔除；床压墙则推开。
    kept_furn, dropped_furn = _resolve_wall_overlap(furn, beds, walls, width, height, report)
    report['dropped_furniture'] += dropped_furn

    # 3b. 多轮推开后仍贴墙的床：本地几何法误检符号保守剔除；VLM 床为模型估算，保留待人工校核。
    kept_beds = []
    for bed in beds:
        if any(rectangles_overlap(bed, w) for w in walls.values()) and bed.get('origin') != 'vlm':
            report['dropped_beds'] += 1
        else:
            kept_beds.append(bed)

    # 4. 重复物件去重（床/家具/服务点）。
    kept = _dedupe(kept_beds + kept_furn + services, report)

    # 4b. 清理 bed_id 已悬空的服务点（对应床被去重删除时）。
    kept_bed_ids = {o['id'] for o in kept if o.get('kind') == 'bed'}
    kept = [o for o in kept
            if o.get('kind') != 'service' or not o.get('bed_id') or o['bed_id'] in kept_bed_ids]

    # 5. 收拢进楼层边界；门跟随所属墙，不参与位置重排。
    for obj in kept:
        _keep_inside(obj, width, height)

    floor['objects'] = list(walls.values()) + kept_doors + kept


def _repair_doors(doors: list[dict], walls: dict, width: float, height: float) -> tuple[list[dict], int]:
    kept: list[dict] = []
    intervals: dict[str, list[tuple[float, float]]] = {}
    dropped = 0
    for door in doors:
        wall = walls.get(door.get('wall_id'))
        if wall is None:
            # 无所属墙：找最近的墙重新挂；找不到则剔除。
            wall = _nearest_wall(door, walls)
            if wall is None:
                dropped += 1
                continue
            door['wall_id'] = wall['id']

        half = door.get('width', 1.0) / 2
        max_off = wall['width'] / 2 - half
        if max_off < 0:
            dropped += 1
            continue  # 墙比门还窄

        off, across = local_point((door['x'], door['y']), wall)
        # 挂错墙：墙厚方向偏差过大，尝试最近墙；仍不行则剔除。
        if abs(across) > DOOR_ACROSS_TOL:
            alt = _nearest_wall(door, {w: v for w, v in walls.items() if w != wall['id']})
            if alt is None:
                dropped += 1
                continue
            wall = alt
            door['wall_id'] = wall['id']
            max_off = wall['width'] / 2 - half
            if max_off < 0:
                dropped += 1
                continue
            off, across = local_point((door['x'], door['y']), wall)

        off = _clamp(off, -max_off, max_off)
        angle = radians(wall.get('rotation', 0))
        door['x'] = round(wall['x'] + off * cos(angle), 3)
        door['y'] = round(wall['y'] + off * sin(angle), 3)
        door['rotation'] = wall.get('rotation', 0)
        door['height'] = wall.get('height', door.get('height', 0.15))

        # 同墙门洞区间重叠：保留先出现的。
        lo, hi = off - half, off + half
        for prev_lo, prev_hi in intervals.setdefault(wall['id'], []):
            if max(lo, prev_lo) < min(hi, prev_hi):
                dropped += 1
                break
        else:
            intervals[wall['id']].append((lo, hi))
            kept.append(door)
    return kept, dropped


def _nearest_wall(obj: dict, walls: dict) -> dict | None:
    best, best_d = None, float('inf')
    for wall in walls.values():
        d = ((obj['x'] - wall['x']) ** 2 + (obj['y'] - wall['y']) ** 2) ** 0.5
        if d < best_d:
            best, best_d = wall, d
    return best


def _space_beds(beds: list[dict], width: float, height: float) -> dict[str, tuple[float, float]]:
    """把同排床位沿横向推开到最小间距，返回 {bed_id: (dx, dy)} 供服务点跟随。"""
    moves: dict[str, tuple[float, float]] = {}
    if len(beds) <= 1:
        return moves
    beds_sorted = sorted(beds, key=lambda b: (b['y'], b['x']))
    rows: list[list[dict]] = []
    for bed in beds_sorted:
        for row in rows:
            if abs(bed['y'] - row[0]['y']) < 0.6:
                row.append(bed)
                break
        else:
            rows.append([bed])

    for row in rows:
        row.sort(key=lambda b: b['x'])
        cursor = -width / 2 + EDGE_MARGIN
        for bed in row:
            half = bed['width'] / 2
            min_x = cursor + half + BED_MIN_GAP
            new_x = max(bed['x'], min_x)
            new_x = min(new_x, width / 2 - EDGE_MARGIN - half)
            dx = round(new_x - bed['x'], 3)
            if abs(dx) > 1e-6:
                bed['x'] = new_x
                moves[bed['id']] = (dx, 0.0)
            cursor = bed['x'] + half
    return moves


def _push_off_wall(obj: dict, walls: dict, width: float, height: float, gap: float = 0.25) -> None:
    """把物件沿所在墙的法向多轮推出墙体外；推到边界内即止，不删除物件。"""
    bx, by = obj.get('width', 0.4) / 2, obj.get('height', 0.4) / 2
    for _ in range(4):
        hit_wall = next((w for w in walls.values() if rectangles_overlap(obj, w)), None)
        if hit_wall is None:
            return
        angle = radians(hit_wall.get('rotation', 0))
        off, across = local_point((obj['x'], obj['y']), hit_wall)
        sign = 1 if across >= 0 else -1
        target_across = sign * (hit_wall.get('height', 0.2) / 2 + by + gap)
        new_x = hit_wall['x'] + off * cos(angle) - target_across * sin(angle)
        new_y = hit_wall['y'] + off * sin(angle) + target_across * cos(angle)
        obj['x'] = round(_clamp(new_x, -width / 2 + bx + 0.05, width / 2 - bx - 0.05), 3)
        obj['y'] = round(_clamp(new_y, -height / 2 + by + 0.05, height / 2 - by - 0.05), 3)


def _resolve_wall_overlap(furn: list[dict], beds: list[dict], walls: dict,
                          width: float, height: float, report: dict) -> tuple[list[dict], int]:
    kept_furn: list[dict] = []
    dropped = 0
    for item in furn:
        hit_wall = next((w for w in walls.values() if rectangles_overlap(item, w)), None)
        hit_bed = next((b for b in beds if rectangles_overlap(item, b)), None)
        if hit_bed is not None:
            # 压床的家具直接剔除，避免与床位穿插。
            dropped += 1
            continue
        if hit_wall is None:
            kept_furn.append(item)
            continue
        if item.get('origin') == 'vlm':
            # VLM 靠墙布置多为坐标估算误差：沿墙推开保留，不按误检删除。
            _push_off_wall(item, walls, width, height)
            kept_furn.append(item)
        else:
            # 本地几何法压墙家具多为误检符号，保守剔除。
            dropped += 1
    # 床压墙：逐堵推开当前仍重叠的墙；推到边界内即止。
    for bed in beds:
        if any(rectangles_overlap(bed, w) for w in walls.values()):
            _push_off_wall(bed, walls, width, height)
            report['pushed'] += 1
    return kept_furn, dropped


def _dedupe(objects: list[dict], report: dict) -> list[dict]:
    kept: list[dict] = []
    for obj in objects:
        duplicate = False
        for other in kept:
            if other.get('kind') != obj.get('kind'):
                continue
            if ((obj['x'] - other['x']) ** 2 + (obj['y'] - other['y']) ** 2) ** 0.5 < DUP_DIST:
                duplicate = True
                break
        if duplicate:
            report['duplicates'] += 1
        else:
            kept.append(obj)
    return kept


def _keep_inside(obj: dict, width: float, height: float) -> None:
    bx, by = _extent(obj)
    obj['x'] = round(_clamp(obj['x'], -width / 2 + bx + 0.05, width / 2 - bx - 0.05), 3)
    obj['y'] = round(_clamp(obj['y'], -height / 2 + by + 0.05, height / 2 - by - 0.05), 3)
