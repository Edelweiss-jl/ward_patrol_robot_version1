"""Building-wide lift definitions and per-floor landing references (schema 3)."""
from copy import deepcopy
import math


LANDING_KEYS = ('entrance_id','waiting_id','exit_id')
DEFAULT_ELEVATOR_CAPACITY = 2
MIGRATION_WARNING = '旧入口的停靠设置不一致，已保留原通行关系；请在统一面板确认停靠楼层。'


def normalize_elevators(document):
    result = deepcopy(document)
    result['schema'] = max(3,result.get('schema',2))
    lifts = result.setdefault('elevators',[])
    if not isinstance(lifts,list):
        raise ValueError('电梯管理数据必须为数组')
    if any(not isinstance(item,dict) or not isinstance(item.get('id'),str) or not isinstance(item.get('name'),str) for item in lifts):
        raise ValueError('电梯必须包含有效的内部标识和名称')
    known = {item['id']:item for item in lifts}
    floor_ids = {floor['id'] for floor in result['floors']}
    groups = {}
    for floor in result['floors']:
        for obj in floor['objects']:
            if obj['kind']=='elevator' and not obj.get('lift_id'):
                key = obj.get('shaft_id','').strip() or obj['id']
                groups.setdefault(key,[]).append((floor['id'],obj))
    used = {lift['name'].casefold() for lift in lifts}
    used.update(key.casefold() for key,items in groups.items() if items[0][1].get('shaft_id','').strip())
    for key,items in groups.items():
        if key in known:
            raise ValueError('旧电梯编号与现有电梯内部标识冲突，请重新关联入口')
        linked = bool(items[0][1].get('shaft_id','').strip())
        number = 1
        while f'E{number}'.casefold() in used:
            number += 1
        name = key if linked else f'E{number}'
        used.add(name.casefold())
        served,landings = [],{}
        actual = {floor:obj for floor,obj in items}
        if len(actual)!=len(items):
            raise ValueError('同一楼层不能有同一部电梯的两个入口')
        for floor,obj in items:
            for fid in [floor,*obj.get('service_floors',[])]:
                if fid in floor_ids and fid not in served:
                    served.append(fid)
            landings[floor] = dict(entrance_id=obj['id'],waiting_id=obj.get('waiting_id'),
                                   exit_id=obj.get('exit_id'),confirmed=True)
            obj['lift_id'] = key
        width = items[0][1].get('width',1.8)
        if type(width) not in (int,float) or not math.isfinite(width) or not .4<=width<=5:
            width = 1.8
        lift = dict(id=key,name=name,served_floors=served,default_width=width,landings=landings)
        connections = {floor:[other for other,target in actual.items() if other!=floor and
            other in obj.get('service_floors',[]) and floor in target.get('service_floors',[])]
            for floor,obj in items}
        if len(items)>1 and any(len(others)!=len(items)-1 for others in connections.values()):
            lift.update(legacy_connections=connections,migration_warning=MIGRATION_WARNING)
        lifts.append(lift)
        for _,obj in items:
            obj.pop('shaft_id',None)
            obj.pop('service_floors',None)
    return result


def shaft_errors(shaft, served_floors):
    if not isinstance(shaft, dict):
        return ['井道定义无效']
    ranges = {'x': (0, 100), 'y': (0, 100), 'length': (1.2, 12), 'width': (1.2, 12),
              'door_width': (.8, 5), 'door_height': (.3, 3), 'approach_depth': (.5, 12),
              'max_load_kg': (1, 10000), 'max_robots': (1, 12)}
    for key, (minimum, maximum) in ranges.items():
        value = shaft.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
            return [f'井道参数 {key} 超出可用范围']
    side = shaft.get('door_side')
    if side not in ('north', 'south', 'east', 'west') or shaft.get('angle') != 0:
        return ['井道门向无效']
    face = shaft['length'] if side in ('north', 'south') else shaft['width']
    if shaft['door_width'] > face or len(served_floors) < 2 or type(shaft['max_robots']) is not int:
        return ['井道门净宽、搭载数量或停靠楼层无效']
    return []


def catalog_errors(document):
    errors = []
    catalog = document.get('elevators',[])
    if not isinstance(catalog,list):
        return ['电梯管理数据必须为数组']
    floors = {floor['id']:floor for floor in document['floors']}
    known,names,used_markers = {},set(),set()
    for lift in catalog:
        if not isinstance(lift,dict) or not isinstance(lift.get('id'),str) or not lift['id'] or lift['id'] in known:
            errors.append('电梯内部标识必须唯一且非空')
            continue
        known[lift['id']] = lift
        name = lift.get('name')
        if not isinstance(name,str) or not 1<=len(name.strip())<=60 or name.strip().casefold() in names:
            errors.append('电梯名称须为 1 至 60 字且不可重复')
        else:
            names.add(name.strip().casefold())
        width = lift.get('default_width',1.8)
        if type(width) not in (int,float) or not math.isfinite(width) or not .4<=width<=5:
            errors.append('电梯默认入口宽度应为 0.4 至 5 米')
        capacity = lift.get('capacity',DEFAULT_ELEVATOR_CAPACITY)
        if type(capacity) is not int or capacity<1:
            errors.append('电梯每趟最多搭载车辆数须为正整数')
        served = lift.get('served_floors')
        if (not isinstance(served,list) or not served or any(not isinstance(fid,str) or fid not in floors for fid in served)
            or len(set(served))!=len(served)):
            errors.append('电梯停靠楼层必须存在且不可重复')
            continue
        if 'shaft' in lift:
            errors.extend(shaft_errors(lift['shaft'], served))
        landings = lift.get('landings',{})
        if not isinstance(landings,dict) or any(fid not in served for fid in landings):
            errors.append('电梯入口只能关联已选择的停靠楼层')
            continue
        for fid,landing in landings.items():
            if not isinstance(landing,dict) or type(landing.get('confirmed',False)) is not bool:
                errors.append('电梯入口定位状态无效')
                continue
            by_id = {obj['id']:obj for obj in floors[fid]['objects']}
            if not landing.get('entrance_id'):
                if landing.get('confirmed') or any(landing.get(key) for key in LANDING_KEYS):
                    errors.append('尚未定位的电梯入口不能启用')
                continue
            for key,kind in zip(LANDING_KEYS,('elevator','waiting','exit')):
                marker = landing.get(key)
                obj = by_id.get(marker)
                if obj is None or obj.get('kind')!=kind or (fid,marker) in used_markers:
                    errors.append(f'{lift.get("name",lift["id"])} 的 {fid} 入口或关联点无效、重复')
                used_markers.add((fid,marker))
            entry = by_id.get(landing.get('entrance_id'),{})
            if entry.get('lift_id')!=lift['id'] or any(entry.get(key)!=landing.get(key) for key in ('waiting_id','exit_id')):
                errors.append('电梯入口与统一管理的关联不一致')
            for key in ('waiting_id','exit_id'):
                marker = by_id.get(landing.get(key),{})
                if marker.get('elevator_id') not in (None,entry.get('id')):
                    errors.append('候梯点或出梯点关联了另一入口')
        connections = lift.get('legacy_connections')
        if connections is not None and (not isinstance(connections,dict) or any(
            origin not in served or not isinstance(targets,list) or any(target not in served for target in targets)
            for origin,targets in connections.items())):
            errors.append('旧版电梯通行关系无效')
    per_floor = set()
    for floor in floors.values():
        for obj in floor['objects']:
            if obj.get('kind')!='elevator' or not obj.get('lift_id'):
                continue
            key = obj['lift_id']
            if not isinstance(key,str) or key not in known:
                errors.append('本层入口引用了不存在的电梯')
                continue
            landings = known[key].get('landings',{})
            landing = landings.get(floor['id'],{}) if isinstance(landings,dict) else {}
            if not isinstance(landing,dict):
                landing = {}
            if (floor['id'],key) in per_floor or landing.get('entrance_id')!=obj['id']:
                errors.append('同一部电梯每层只能关联一个入口，且须登记在统一管理中')
            per_floor.add((floor['id'],key))
    return errors
