"""Persistent map, fleet, template and saved-run HTTP operations."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import math
from .census import BedCensus, service_beds
from pathlib import Path
import re
import threading
import sqlite3
from .incidents import Incidents
from .replay import FrameIndex, last_frame
from urllib.parse import urlparse, parse_qs
from uuid import uuid4
from ward_patrol.maps.geometry import MapStore, blank_map, copy_floor, validate, compile_floor, Planner, DEFAULT_MODELS, legacy_map
from ward_patrol.maps.templates import hospital_templates
from ward_patrol.runtime.editable import normalize_patrol_fields, validate_models, validate_parking_assignments, validate_setup
from ward_patrol.runtime.elevator import Ride, build_elevators, cross_floor_route
from ward_patrol_web.run_visibility import visible_run_data


TASK_NUMBER_TIMEZONE = timezone(timedelta(hours=8))
TERMINAL_VISIT_STATES = {'completed', 'cancelled', 'expired'}


class TaskBedConflict(ValueError):
    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__('\n'.join(f"{item['label']} 重复选择（未完成任务 {item['task_number']}）"
                                  for item in conflicts))


class VacantTaskBeds(ValueError):
    def __init__(self, beds):
        self.conflicts = beds
        super().__init__('空床不能加入巡查队列：' + '、'.join(item['label'] for item in beds))


class Workspace:
    def __init__(self, root='outputs'):
        self.root=Path(root)
        self.maps=MapStore(self.root/'maps')
        self.lock=threading.RLock()
        self.census = BedCensus(self)
        self.incidents = Incidents(self)
        self.frames = FrameIndex()
        self._deleted_ids_cache = {}
        self._recovery_cache = {}
        legacy_templates = ('corridor', 'ring')
        templates = list(hospital_templates())
        self.template_ids = {*legacy_templates, *(template['id'] for template in templates)}
        for kind in legacy_templates:
            if not self.maps.has_history(kind):
                self.maps.save(legacy_map(kind))
        for template in templates:
            if not self.maps.has_history(template['id']):
                self.maps.save(template)

    def _is_template(self, version):
        return version['version'] == 1 and version['id'] in self.template_ids

    def census_map(self, map_id, version):
        if not isinstance(map_id, str) or type(version) is not int or version < 1:
            raise ValueError('请选择地图版本')
        document = next((document for document in self.maps.list()
                         if document['id'] == map_id and document['version'] == version), None)
        if document is None:
            raise ValueError('地图版本不可用，请重新选择地图')
        return document

    def check_beds(self, record, version=None):
        if version is None:
            version = max((m['version'] for m in self.maps.list() if m['id']==record['map_id']), default=0)
        document = self.census_map(record['map_id'], version)
        services = {obj['id']: obj.get('name') or obj['id'] for floor in document['floors']
                    for obj in floor['objects'] if obj['kind']=='service'}
        if set(record['beds']) - services.keys():
            raise ValueError('地图已变化，请重新选择巡检点')
        vacant = self.census.vacant_services(service_beds(document), record['beds'])
        if vacant:
            labels = dict(zip(record['beds'], record.get('bed_labels', record['beds'])))
            raise VacantTaskBeds([dict(bed_id=key, label=labels.get(key, services[key])) for key in sorted(vacant)])

    def rerun_task(self, data, runner):
        with self.lock:
            source = next((task for task in self.editor_tasks(data['map_id'], runner)
                           if task['id']==data['id']), None)
            if not source or source['status']!='published' or not source['completed'] or source.get('archived'):
                raise ValueError('仅可重新执行已完成且未归档的任务')
            if any(case.get('check_id') == source['id'] for case in self.incidents._read().values()):
                raise ValueError('复检任务请从异常处理流程下发')
            record = {k: source[k] for k in ('map_id','beds','bed_labels','count','period','task')}
            record.update(request_id=data['request_id'], version=data['version'],
                          notes='重新执行 ' + source.get('display_number',source['id']) + ' ' + source['notes'])
            if getattr(runner, 'engine', None)=='zhongyi':
                from .zhongyi_runtime import validate_patrol
                validate_patrol(record)
            return self.save_editor_task(record, runner)

    def _map_index(self, versions):
        return [dict(version, template=self._is_template(version)) for version in versions]

    def save_map(self, data):
        document = dict(data)
        template_draft = document.pop('template', False)
        version = document.get('version', 0)
        if document.get('id') in self.template_ids and (version == 1 or (version == 0 and template_draft is True)):
            document['id'] = uuid4().hex
        return self.maps.save(document)

    def export_ifc(self, data):
        try:
            from ward_patrol.map_extract.bim_export import export_ifc_bytes
        except ImportError as exc:
            raise ValueError('请安装 requirements_bim.txt 和 requirements_plan_extract.txt 中的依赖') from exc
        document = data.get('map')
        if not isinstance(document, dict):
            raise ValueError('缺少地图数据')
        return export_ifc_bytes(document)

    def configuration(self):
        path=self.root/'editor_config.json'
        if path.exists():
            return json.loads(path.read_text(encoding='utf-8'))
        return dict(models=deepcopy(DEFAULT_MODELS),instances=[],templates=[])

    def save_configuration(self, data):
        validate_parking_assignments(data.get('instances', []))
        with self.lock:
            self._write_configuration(data)
        return data

    def _write_configuration(self, data):
        self._write_json(self.root/'editor_config.json', data)

    def _write_json(self, path, data):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)

    @property
    def task_queue_path(self):
        return self.root/'editor_tasks.json'

    def _task_records(self):
        path = self.task_queue_path
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}

    def _task_bed_locations(self, map_id, version=None):
        document = max((item for item in self.maps.list(include_archived=version is not None)
                        if item['id'] == map_id and (version is None or item['version'] == version)),
                       key=lambda item: item['version'], default=None)
        return service_beds(document) if document else {}

    def _vacant_task_beds(self, task, locations):
        beds = task['beds']
        retained = Counter(int(visit) % len(beds) for visit in task.get('retained_visit_states', {}))
        remaining = [bed for index, bed in enumerate(beds) if retained[index] < task['count']]
        vacant = self.census.vacant_services(locations, remaining)
        return [dict(bed_id=bed, label=label) for bed, label in zip(beds, task['bed_labels']) if bed in vacant]

    def save_editor_task(self, data, runner=None):
        created_at = datetime.now(timezone.utc)
        map_id, request_id = data['map_id'], data['request_id']
        if not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise ValueError('保存请求编号无效')
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', map_id):
            raise ValueError('地图编号无效')
        fields = normalize_patrol_fields(data)
        labels = data.get('bed_labels', fields['beds'])
        if not isinstance(labels, list) or len(labels) != len(fields['beds']) or any(not isinstance(label, str) for label in labels):
            raise ValueError('床位显示名称不匹配')
        notes = data.get('notes', '')
        if not isinstance(notes, str):
            raise ValueError('备注应为文本')
        record = dict(request_id=request_id, map_id=map_id, bed_labels=labels, notes=notes.strip(), **fields)
        with self.lock:
            records = self._task_records()
            old = next((task for task in records.values() if task.get('request_id') == request_id), None)
            if old:
                if any(old[key] != value for key, value in record.items()):
                    raise ValueError('此保存请求已用于另一份任务内容')
                return old
            version = data.get('version', data.get('map_version'))
            if version is not None:
                self.check_beds(record, version)
            elif getattr(runner, 'census', self.census) is not None:
                vacant = self._vacant_task_beds(record, self._task_bed_locations(map_id))
                if vacant:
                    raise VacantTaskBeds(vacant)
            state = runner.snapshot() if runner is not None else {}
            self._reconcile_task_publications(records, state)
            self._check_unfinished_bed_conflicts(record, records, state)
            day = created_at.astimezone(TASK_NUMBER_TIMEZONE).strftime('%Y%m%d')
            prefix = f'PATROL-{day}-'
            display_numbers = {task.get('display_number') or task['id']
                               for task in records.values() if task['status'] != 'deleted'}
            number = 1
            while f'{prefix}{number:04d}' in display_numbers:
                number += 1
            display_number = f'{prefix}{number:04d}'
            # A deleted patrol's internal ID can still be present in run snapshots.
            while f'{prefix}{number:04d}' in records:
                number += 1
            task_id = f'{prefix}{number:04d}'
            if display_number != task_id:
                record['display_number'] = display_number
            records[task_id] = dict(record, id=task_id, created_at=created_at.isoformat(), status='queued')
            self._write_json(self.task_queue_path, records)
            return records[task_id]

    def _task_bed_occupancy(self, map_id, records, state):
        relevant = [task for task in records.values() if task['map_id'] == map_id]
        if not relevant and state.get('map_id') != map_id:
            return {}, {}, {}, {}
        bed_keys = {}
        maps = [document for document in self.maps.list(include_archived=True) if document['id'] == map_id]
        active_run = state.get('run_id') if state.get('map_id') == map_id else None
        if active_run and self.maps.was_deleted(map_id, state.get('map_version')):
            try:
                document = json.loads((self.root/'runs'/active_run/'map.json').read_text(encoding='utf-8'))
                if 'floors' in document:
                    maps.append(document)
            except (OSError, ValueError):
                pass
        for document in sorted(maps, key=lambda item: item['version'], reverse=True):
            for floor in document['floors']:
                for obj in floor['objects']:
                    if obj['kind'] == 'service':
                        bed_keys.setdefault(obj['id'], (floor['id'], obj.get('bed_id') or obj['id']))

        def key(bed):
            return bed_keys.get(bed, (None, bed))

        def groups(snapshot):
            # 同一份任务可能有"重新执行"的第二轮（patrol_id 带 #n）。队列里
            # 只看最新一轮：否则上一轮的 completed 会和这一轮的 pending 混在
            # 一起，进度永远算不对、任务也永远"结束不了"。
            specs = snapshot.get('task_specs', {})
            generations = {}
            for task in snapshot.get('tasks', []):
                task_id = task['task_id']
                raw = specs.get(task_id, {}).get('patrol_id') or task_id
                base, _, suffix = raw.partition('#')
                generations.setdefault(base, {}).setdefault(int(suffix or 0), []).append(task)
            return {base: levels[max(levels)] for base, levels in generations.items()}

        active_id = state.get('run_id')
        active_groups = groups(state) if state.get('map_id') == map_id else {}
        run_groups = {active_id: active_groups}
        occupied, conflicts_by_task, visit_states = {}, {}, {}
        known_ids = {task['id'] for task in relevant}
        for patrol_id, visits in active_groups.items():
            if patrol_id not in known_ids and any(task['status'] != 'completed' for task in visits):
                for task in visits:
                    occupied.setdefault(key(task['bed_id']), patrol_id)

        # Preserve existing assignments before evaluating older queued records for conflicts.
        ordered = sorted(relevant, key=lambda task: task['status'] not in ('published', 'publishing'))
        for task in ordered:
            if task.get('archived') or task['status'] == 'deleted':
                continue
            statuses = list(task.get('retained_visit_states', {}).values())
            if task['status'] == 'published':
                run_id = task.get('run_id')
                if run_id not in run_groups:
                    run_groups[run_id] = groups(self._recovery_snapshot(run_id))
                visits = run_groups[run_id].get(task['id'], [])
                statuses.extend(visit['status'] for visit in visits)
            if statuses:
                visit_states[task['id']] = statuses
            if len(statuses) == len(task['beds'])*task['count'] and all(status == 'completed' for status in statuses):
                continue
            conflicts = self._task_bed_conflicts(task, bed_keys, occupied)
            if conflicts:
                conflicts_by_task[task['id']] = conflicts
            for bed in task['beds']:
                occupied.setdefault(key(bed), task.get('display_number') or task['id'])
        return bed_keys, occupied, visit_states, conflicts_by_task

    @staticmethod
    def _task_bed_conflicts(record, bed_keys, occupied):
        conflicts = []
        for bed, label in zip(record['beds'], record['bed_labels']):
            owner = occupied.get(bed_keys.get(bed, (None, bed)))
            if owner:
                conflicts.append(dict(bed_id=bed, label=label, task_number=owner))
        return conflicts

    def _check_unfinished_bed_conflicts(self, record, records, state):
        bed_keys, occupied, _, _ = self._task_bed_occupancy(record['map_id'], records, state)
        conflicts = self._task_bed_conflicts(record, bed_keys, occupied)
        if conflicts:
            raise TaskBedConflict(conflicts)

    def _latest_task_snapshot(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch('[a-f0-9]{32}', run_id):
            return {}
        folder = self.root/'runs'/run_id
        final = folder/'snapshot.json'
        if final.exists():
            try:
                return json.loads(final.read_text(encoding='utf-8'))
            except json.JSONDecodeError:
                pass
        return last_frame(folder/'snapshots.jsonl')

    def _reconcile_task_publications(self, records, state):
        active_id = state.get('run_id')
        pending = {}
        for task in records.values():
            if task['status'] == 'publishing':
                pending.setdefault(task['run_id'], []).append(task)
        changed = False
        for run_id, tasks in pending.items():
            if run_id == active_id:
                events = state.get('events', [])
            else:
                path = self.root/'runs'/run_id/'events.jsonl'
                events = self._read_json_lines(path)
            results = {event['command_id']: event for event in events
                       if event['event'] in ('command_applied', 'command_rejected')}
            for task in tasks:
                event = results.get(task['command_id'])
                committed = False
                if not event and run_id != active_id:
                    recovered = self._recovery_snapshot(run_id)
                    committed = any(spec.get('patrol_id') == self._execution_id(task)
                                    for spec in recovered.get('task_specs',{}).values())
                if committed or event and event['event'] == 'command_applied':
                    task['status'] = 'published'
                    changed = True
                elif event or run_id != active_id:
                    automatic = 'request_id' in task
                    task['status'] = 'queued' if automatic else 'saved'
                    task['error'] = event['reason'] if event else (
                        '原巡查运行已结束，等待进入新的运行。' if automatic else '原巡查运行已结束，请重新发布。')
                    changed = True
        if self._recover_interrupted_tasks(records, None if state.get('ended') else active_id) or changed:
            self._write_json(self.task_queue_path, records)

    def _recover_interrupted_tasks(self, records, active_id):
        old_runs = {}
        changed = False
        for task in records.values():
            run_id = task.get('run_id')
            if (task['status'] != 'published' or task.get('archived') or not run_id or run_id == active_id):
                continue
            if run_id not in old_runs:
                old_runs[run_id] = self._recovery_snapshot(run_id)
            snapshot = old_runs[run_id]
            retained = dict(task.get('retained_visit_states', {}))
            specs = snapshot.get('task_specs', {})
            visits = [visit for visit in snapshot.get('tasks', [])
                      if specs.get(visit['task_id'], {}).get('patrol_id') == self._execution_id(task)]
            available = [index for index in range(len(task['beds'])*task['count']) if str(index) not in retained]
            if len(visits)==len(available) and all(v['status'] in TERMINAL_VISIT_STATES for v in visits):
                continue
            if not visits and not (self.root/'runs'/run_id/'map.json').is_file():
                continue
            for index, visit in zip(available,visits):
                actual = specs[visit['task_id']].get('visit_index',index)
                if visit['status'] in ('completed','cancelled','expired'):
                    retained[str(actual)] = visit['status']
            task.setdefault('previous_runs',[]).append(run_id)
            task.update(status='queued', retained_visit_states=retained, resumed_from=run_id)
            task.pop('error', None)
            changed = True
        return changed

    @staticmethod
    def _file_stamp(path):
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def _recovery_snapshot(self, run_id):
        if not isinstance(run_id, str) or not re.fullmatch('[a-f0-9]{32}', run_id):
            return {}
        folder = self.root/'runs'/run_id
        # Both engines persist JSON frames. Native jobs can also commit to SQLite first.
        files = ('snapshot.json', 'snapshots.jsonl', 'events.jsonl', 'commands.jsonl',
                 'zhongyi.sqlite3', 'zhongyi.sqlite3-wal')
        stamp = tuple(self._file_stamp(folder/name) for name in files)
        cached = self._recovery_cache.get(run_id)
        if cached and cached[0] == stamp:
            return cached[1]
        snapshot = self._recovery_snapshot_uncached(folder)
        result = {key: snapshot[key] for key in ('tasks', 'task_specs') if key in snapshot}
        self._recovery_cache[run_id] = stamp, result
        return result

    def _recovery_snapshot_uncached(self, folder):
        # A final snapshot is authoritative. After interruption, complete the last snapshot from the event log.
        if (folder/'snapshot.json').is_file():
            try:
                return json.loads((folder/'snapshot.json').read_text(encoding='utf-8'))
            except (ValueError,UnicodeError):
                pass
        snapshot = self._latest_task_snapshot(folder.name)
        visits = {visit['task_id']:dict(visit) for visit in snapshot.get('tasks', [])}
        specs = {key:dict(value) for key,value in snapshot.get('task_specs', {}).items()}
        last_event_id = snapshot.get('events', [{}])[-1].get('event_id',0) if snapshot.get('events') else 0
        statuses = {'task_completed':'completed','task_cancelled':'cancelled','task_expired':'expired'}
        commands = {entry['command']['command_id']:entry['command']
                    for entry in self._read_json_lines(folder/'commands.jsonl')
                    if entry['command'].get('action')=='retry_task'}
        for event in self._read_json_lines(folder/'events.jsonl'):
            if event.get('event_id',0)<=last_event_id:
                continue
            task_id = event.get('task_id')
            name = event['event']
            if name == 'task_created':
                visits.setdefault(task_id,dict(task_id=task_id,bed_id=event['bed_id'],status='pending'))
            elif name == 'patrol_created':
                for visit_id in event.get('visit_task_ids', []):
                    specs.setdefault(visit_id,{})['patrol_id'] = event['patrol_id']
            elif name in statuses and task_id in visits:
                visits[task_id]['status'] = statuses[name]
            elif name == 'command_applied' and event.get('command_id') in commands:
                retry_id = commands[event['command_id']]['task_id']
                if retry_id in visits and visits[retry_id]['status']!='completed':
                    visits[retry_id]['status'] = 'pending'
        # Native jobs commit before JSON frames and events. Recover even that gap.
        database = folder/'zhongyi.sqlite3'
        if database.is_file():
            conn = sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True)
            try:
                for job,request,bed,status in conn.execute(
                        'SELECT id,request_id,destination,status FROM robot_jobs ORDER BY id'):
                    patrol,_,index = request.rpartition(':')
                    if patrol and index.isdigit():
                        visits[str(job)] = dict(task_id=str(job),bed_id=bed,status=status)
                        specs[str(job)] = dict(patrol_id=patrol,visit_index=int(index))
            finally:
                conn.close()
        return dict(tasks=list(visits.values()),task_specs=specs)

    @staticmethod
    def _execution_id(task):
        if task.get('rerun_count'):
            return f"{task['id']}#{task['rerun_count']}"
        return task['id']

    def editor_tasks(self, map_id, runner, map_version=None):
        with self.lock:
            records = self._task_records()
            state = runner.snapshot()
            self._reconcile_task_publications(records, state)
            if self._assign_legacy_task_numbers(records):
                self._write_json(self.task_queue_path, records)
            _, _, visit_states, conflicts = self._task_bed_occupancy(map_id, records, state)
            version = map_version or (state.get('map_version') if state.get('map_id') == map_id else None)
            locations = self._task_bed_locations(map_id, version)
            results = []
            for task in records.values():
                if task['map_id'] != map_id or task['status'] == 'deleted':
                    continue
                statuses = visit_states.get(task['id'], [])
                if task.get('archived'):
                    statuses = task.get('archive_states',statuses)
                vacant = self._vacant_task_beds(task, locations) if task['status'] in ('queued', 'saved') else []
                results.append(dict(task, vacant_beds=vacant, completed=len(statuses)==len(task['beds'])*task['count'] and all(status == 'completed' for status in statuses),
                                    visit_states=statuses, bed_conflicts=conflicts.get(task['id'], [])))
            return results

    def archived_tasks(self):
        with self.lock:
            records = self._task_records()
            archived = [task for task in records.values() if task.get('archived')]
            if not archived:
                return []
            if self._assign_legacy_task_numbers(records):
                self._write_json(self.task_queue_path, records)
            tasks = [dict(id=task['id'], number=task.get('display_number') or task['id'], map_id=task['map_id'],
                          request_id=task.get('request_id'),
                          beds=task.get('bed_labels', task.get('beds', [])),
                          created_at=task.get('created_at'), archived_at=task.get('archived_at'),
                          run_id=task.get('run_id')) for task in archived]
        return sorted(tasks, key=lambda task: task['archived_at'] or task['created_at'] or '', reverse=True)

    def rerun_editor_task(self, data, runner):
        """把一条已经结束的巡查任务重新排进当前巡查队列。

        只是把这条任务记录退回「待分配」、清空本单的断点进度，任务编号、
        床位清单、服务参数都不动——所以重跑出来的是同一件事，历史运行记录
        也还挂在原来那次巡查上，不会被覆盖。
        """
        task_id = data.get('id')
        with self.lock:
            records = self._task_records()
            state = runner.snapshot()
            self._reconcile_task_publications(records, state)
            task = records.get(task_id)
            if task is None or task.get('status') == 'deleted':
                raise ValueError('任务记录不存在，请刷新任务队列后重试')
            if task['map_id'] != data.get('map_id') or task.get('request_id') != data.get('request_id'):
                raise ValueError('任务记录已变化，请刷新队列后重试')
            if any(case.get('check_id') == task_id for case in self.incidents._read().values()):
                raise ValueError('复检任务请从异常处理流程下发')
            if task.get('archived'):
                raise ValueError('已归档的任务不能重新执行，请先在归档管理中恢复')
            # 当前巡查跑的是另一张地图：排进去也不可能被执行，直接说清楚。
            # （没有进行中的巡查时不拦，排好队等下次「准备巡查」。）
            if state.get('map_id') and state['map_id'] != task['map_id'] and not state.get('ended'):
                raise ValueError('这项任务属于另一张地图，请切换到对应地图后再执行')
            if task['status'] in ('saved', 'queued', 'publishing'):
                raise ValueError('任务已经在队列里，无需重新执行')
            _, _, visit_states, _ = self._task_bed_occupancy(task['map_id'], records, state)
            statuses = visit_states.get(task_id, [])
            if statuses and any(status not in TERMINAL_VISIT_STATES for status in statuses):
                raise ValueError('任务还在执行中，请等本单结束后再重新执行')
            total = len(task['beds']) * task['count']
            # 去掉 run_id 才会被当前巡查重新接收（否则"本 run 已发布过"会被跳过）
            for key in ('retained_visit_states', 'resumed_from', 'command_id', 'error', 'run_id'):
                task.pop(key, None)
            # 当前巡查还没开始（或已经结束）时也能重新执行：先退回「待分配」，
            # 等用户点「准备巡查」起新一轮运行，submit_queued_editor_tasks 会把
            # 它自动排进去。以前这里直接报"请先准备巡查"，按钮等于不能用。
            live = (state.get('map_id') == task['map_id'] and state.get('started')
                    and not state.get('ended'))
            task.update(status='queued', rerun_count=int(task.get('rerun_count', 0)) + 1,
                        rerun_at=datetime.now(timezone.utc).isoformat(), rerun_beds=total)
            if not live:
                task['rerun_pending_run'] = True
            else:
                task.pop('rerun_pending_run', None)
            self._write_json(self.task_queue_path, records)
            return dict(rerun=True, id=task_id, beds=total, pending_run=not live,
                        number=task.get('display_number') or task_id)

    def delete_editor_task(self, data, runner, *, permanent=False):
        task_id = data['id']
        with self.lock:
            records = self._task_records()
            state = runner.snapshot()
            self._reconcile_task_publications(records, state)
            task = records.get(task_id)
            if task is None or task['status'] == 'deleted':
                return {'deleted': False}
            if task['map_id'] != data['map_id'] or task.get('request_id') != data.get('request_id'):
                raise ValueError('任务记录已变化，请刷新队列后重试')
            if (permanent or not task.get('archived') and task['status']!='published') and any(
                    c.get('check_id')==task_id and c['status']=='checking' for c in self.incidents._read().values()):
                raise ValueError('请先完成复检确认或退回整改')
            if task.get('archived'):
                if permanent:
                    return self._delete_published_task(records, task)
                return {'deleted': False, 'archived': True}
            if task['status'] == 'published':
                _, _, visit_states, _ = self._task_bed_occupancy(task['map_id'], records, state)
                statuses = visit_states.get(task_id, [])
                if (statuses and len(statuses) == len(task['beds']) * task['count']
                        and all(status in TERMINAL_VISIT_STATES for status in statuses)):
                    if permanent:
                        return self._delete_published_task(records, task)
                    task['archive_states'] = statuses
                    task['archived'] = True
                    task['archived_at'] = datetime.now(timezone.utc).isoformat()
                    self._write_json(self.task_queue_path, records)
                    return {'deleted': True, 'archived': True}
            if task['status'] not in ('saved', 'queued'):
                raise ValueError('任务尚未结束，无法删除')
            if task.get('resumed_from') or task.get('rerun_count'):
                return self._delete_published_task(records, task)
            del records[task_id]
            self._write_json(self.task_queue_path, records)
            return {'deleted': True}

    def _delete_published_task(self, records, task):
        # The stable ID keeps task data filtered across all runs, including interrupted runs.
        records[task['id']] = dict(id=task['id'], map_id=task['map_id'], status='deleted',
                                   rerun_count=task.get('rerun_count', 0))
        self._write_json(self.task_queue_path, records)
        return {'deleted': True}

    def _deleted_patrol_ids(self, map_id):
        """被删除的任务编号集合。

        这个函数以前每次调用都要把 task_queue.json 读出来再解析；而它挂在
        `/api/state`、SSE 流和床位页的调用链上，每秒会被调几十次，任务一多
        整个服务就被"读文件"拖住。任务记录只在写入时才会变，所以按文件
        (mtime, size) 缓存一次解析结果即可。
        """
        with self.lock:
            stamp = self._file_stamp(self.task_queue_path)
            if stamp is None:
                return set()
            cached = self._deleted_ids_cache.get(map_id)
            if cached and cached[0] == stamp:
                return cached[1]
            deleted = set()
            for task in self._task_records().values():
                if task['map_id'] == map_id and task['status'] == 'deleted':
                    deleted.add(task['id'])
                    deleted.update(f"{task['id']}#{i}" for i in range(1, task.get('rerun_count', 0) + 1))
            self._deleted_ids_cache[map_id] = (stamp, deleted)
            return deleted

    def visible_snapshot(self, snapshot):
        frames, _ = visible_run_data([snapshot], snapshot.get('events', []),
                                     self._deleted_patrol_ids(snapshot.get('map_id')))
        return frames[0]

    @staticmethod
    def _assign_legacy_task_numbers(records):
        used = {task['display_number'] for task in records.values() if task.get('display_number')}
        next_number = {}
        changed = False
        for task_id, task in records.items():
            if task['status'] == 'deleted' or task.get('display_number') or not re.fullmatch(r'TASK-[a-f0-9]{32}', task_id):
                continue
            day = 'LEGACY'
            try:
                timestamp = datetime.fromisoformat(task.get('created_at') or '')
            except ValueError:
                pass
            else:
                if timestamp.tzinfo is not None:
                    day = timestamp.astimezone(TASK_NUMBER_TIMEZONE).strftime('%Y%m%d')
            prefix = f'PATROL-{day}-L'
            number = next_number.get(prefix, 1)
            while f'{prefix}{number:04d}' in used:
                number += 1
            alias = f'{prefix}{number:04d}'
            task['display_number'] = alias
            used.add(alias)
            next_number[prefix] = number + 1
            changed = True
        return changed

    def publish_editor_tasks(self, data, runner):
        ids = data.get('ids')
        if not isinstance(ids, list) or not ids or any(not isinstance(task_id, str) for task_id in ids):
            raise ValueError('请先勾选要发布的任务')
        with self.lock:
            state = runner.snapshot()
            if state.get('ended') or not state.get('map_id') or any(state.get(key) != data.get(key) for key in ('run_id','map_id','map_version')):
                raise ValueError('请为当前地图版本准备巡查后再发布')
            records = self._task_records()
            self._reconcile_task_publications(records, state)
            tasks = [records.get(task_id) for task_id in dict.fromkeys(ids)]
            if any(task is None or task['map_id'] != state['map_id'] for task in tasks):
                raise ValueError('所选任务不属于当前地图')
            tasks = [task for task in tasks if task['status'] in ('saved', 'queued')]
            if not tasks:
                return {'submitted': 0}
            if sum(task['count'] * len(task['beds']) for task in tasks) > 1000:
                raise ValueError('单次最多发布 1000 个床位巡检项，请分批选择')
            _, _, _, conflicts = self._task_bed_occupancy(state['map_id'], records, state)
            blocked = [item for task in tasks for item in conflicts.get(task['id'], [])]
            if blocked:
                raise TaskBedConflict(blocked)
            locations = (self._task_bed_locations(state['map_id'], state.get('map_version'))
                         if state.get('census_enabled', True) else {})
            vacant = [item for task in tasks for item in self._vacant_task_beds(task, locations)]
            if vacant:
                raise VacantTaskBeds(vacant)
            self._submit_editor_tasks(records, tasks, state['run_id'], runner.submit)
            return {'submitted': len(tasks)}

    def submit_queued_editor_tasks(self, state, submit):
        if not state.get('map_id') or not state.get('started') or state.get('paused'):
            return
        with self.lock:
            records = self._task_records()
            self._reconcile_task_publications(records, state)
            ready = [task for task in records.values() if task['status'] == 'queued'
                     and task['map_id'] == state['map_id'] and task.get('run_id') != state['run_id']]
            if not ready:
                return
            _, _, _, conflicts = self._task_bed_occupancy(state['map_id'], records, state)
            locations = (self._task_bed_locations(state['map_id'], state.get('map_version'))
                         if state.get('census_enabled', True) else {})
            for task in ready:
                if task['id'] not in conflicts and not self._vacant_task_beds(task, locations):
                    self._submit_editor_tasks(records, [task], state['run_id'], submit)

    def _submit_editor_tasks(self, records, tasks, run_id, submit):
        command_id = uuid4().hex
        for task in tasks:
            task.update(status='publishing', run_id=run_id, command_id=command_id)
            task.pop('error', None)
        self._write_json(self.task_queue_path, records)
        payload = []
        for task in tasks:
            entry = {key: task[key] for key in ('id','beds','count','period','task')}
            entry['display_number'] = task.get('display_number')
            entry['skip_visits'] = sorted(map(int,task.get('retained_visit_states', {})))
            # 重新执行过的任务在同一轮巡查里已经有了同编号的一轮，第二轮的
            # patrol_id 加上 #n 区分代号，任务编号和床位清单保持不变。
            if task.get('rerun_count'):
                entry['patrol_id'] = self._execution_id(task)
            payload.append(entry)
        submit(dict(action='publish_patrols', run_id=run_id, command_id=command_id, records=payload))

    def update_model(self, command):
        with self.lock:
            data = self.configuration()
            models = data['models']
            if command.get('action') == 'save':
                model = command['model']
                if not isinstance(model, dict) or not isinstance(model.get('name'), str) or not model['name'].strip():
                    raise ValueError('请填写车型名称')
                validate_models([model])
                model_id = model['id']
                index = next((i for i, item in enumerate(models) if item['id'] == model_id), len(models))
                models[index:index+1] = [model]
            elif command.get('action') == 'delete':
                model_id = command['id']
                used = [item['id'] for item in data['instances'] if item.get('model_id') == model_id]
                if used:
                    raise ValueError('已保存的车辆 '+ '、'.join(used)+' 正在使用该车型，请先为这些车辆更换车型并保存车队。')
                data['models'] = [item for item in models if item['id'] != model_id]
            else:
                raise ValueError('未知车型操作')
            self._write_configuration(data)
            return data['models']

    @staticmethod
    def _read_json_lines(path):
        if not path.exists():
            return []
        with path.open('rb') as file:
            result = []
            for line in file:
                try:
                    result.append(json.loads(line))
                except (json.JSONDecodeError,UnicodeError):
                    continue
            return result

    def read_run(self, identity, start=None, count=32):
        if not re.fullmatch('[a-f0-9]{32}',identity):
            raise ValueError('运行 ID 无效')
        folder=self.root/'runs'/identity
        document = json.loads((folder/'map.json').read_text(encoding='utf-8'))
        if start is None:
            rows = self._read_json_lines(folder/'snapshots.jsonl')
            total = len(rows)
        else:
            if start < 0 or not 1 <= count <= 100:
                raise ValueError('回放起点或页大小无效')
            rows,total = self.frames.page(folder/'snapshots.jsonl',start,count)
            for row in rows:
                row.pop('events',None)
        deleted = self._deleted_patrol_ids(document.get('id') or document.get('map_id'))
        events = self._read_json_lines(folder/'events.jsonl') if not start or deleted else []
        # Early frames may predate the event associating a visit with its patrol.
        if deleted and start is not None:
            rows.append(self._latest_task_snapshot(identity))
        snapshots, events = visible_run_data(rows,events,deleted)
        if deleted and start is not None:
            snapshots.pop()
        if start:
            return dict(snapshots=snapshots,total=total,start=start)
        return dict(map=document, snapshots=snapshots, events=events, total=total,start=start or 0,
                    input=json.loads((folder/'input.json').read_text(encoding='utf-8')))

    def get(self, path):
        url=urlparse(path)
        if url.path=='/api/maps':
            return self._map_index(self.maps.list_with_names())
        if url.path=='/api/maps/manage':
            return self._map_index(self.maps.catalog())
        if url.path=='/api/archives/tasks':
            return self.archived_tasks()
        if url.path=='/api/editor/config':
            return self.configuration()
        if url.path=='/api/editor/models':
            return deepcopy(DEFAULT_MODELS[0])
        if url.path=='/api/runs/summary':
            records=[]
            for path in (self.root/'runs').glob('*/map.json'):
                try:
                    document=json.loads(path.read_text(encoding='utf-8'))
                    snapshots=path.parent/'snapshots.jsonl'
                    records.append(dict(id=path.parent.name,name=document.get('name',document.get('map_id','历史病区')),
                        version=document.get('version',1),created_at=path.stat().st_mtime,
                        has_snapshots=snapshots.is_file() and snapshots.stat().st_size>0))
                except (OSError,ValueError):
                    continue
            return sorted(records,key=lambda record:record['created_at'],reverse=True)
        if url.path=='/api/replay':
            query = parse_qs(url.query)
            return self.read_run(query.get('run_id',[''])[0],int(query.get('start',[0])[0]),
                                 int(query.get('count',[32])[0]))
        return None

    @staticmethod
    def astar_trace(data):
        document = data['map']
        check = validate(document)
        if not check['valid']:
            raise ValueError('请先修正地图：' + '；'.join(check['structure'] + check['geometry']))
        floor = next((floor for floor in document['floors'] if floor['id'] == data.get('floor_id')), None)
        if floor is None:
            raise ValueError('找不到机器人所在楼层')
        service = next((obj for obj in floor['objects'] if obj['kind'] == 'service'
                        and obj.get('bed_id') and obj['id'] == data.get('service_id')), None)
        if service is None:
            raise ValueError('请选择与机器人同层的床旁服务点')
        model, start = data.get('model'), data.get('start')
        if not isinstance(model, dict):
            raise ValueError('请选择机器人车型')
        validate_models([model])
        if (not isinstance(start, list) or len(start) != 2
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in start)):
            raise ValueError('机器人起点坐标无效')
        planner = Planner(floor, model)
        return planner.trace_route(start, (service['x'], service['y'])) | dict(rectangles=planner.rectangles)

    def post(self, path, data, engine='editable'):
        if path=='/api/maps/astar-trace':
            return self.astar_trace(data)
        if path=='/api/maps/manage':
            return self.maps.manage_versions(data.get('action'), data.get('versions'))
        if path=='/api/maps/blank':
            return blank_map(data.get('name','新病区'))
        if path in ('/api/maps/plan-bounds', '/api/maps/extract-plan'):
            try:
                from ward_patrol.map_extract.extract import extract_plan, plan_bounds
                from ward_patrol.map_extract.vlm import extract_plan_vlm, VLMError
                from ward_patrol.detect.service import get_detect_service
            except ImportError as exc:
                raise ValueError('请安装 requirements_plan_extract.txt 中的依赖') from exc
        if path=='/api/maps/plan-bounds':
            try:
                return plan_bounds(data.get('image',''), data.get('width_m'))
            except ValueError as exc:
                return dict(error=str(exc))
        if path=='/api/maps/extract-plan':
            service = get_detect_service()
            source = data.get('source')
            fallback_note = ''
            if source == 'vlm':
                try:
                    document, stats = extract_plan_vlm(data.get('image',''),
                                                       data.get('name','云端视觉识别草案'),
                                                       width_m=data.get('width_m'))
                    return dict(map=document, stats=stats, detect=False, source='vlm')
                except VLMError as exc:
                    fallback_note = f'云端视觉模型未成功（{exc}），已回退本地几何法。'
            detector = service.detector() if data.get('detect') else None
            document, stats = extract_plan(data.get('image',''), data.get('name','平面图草案'),
                                         data.get('width_m'), detector=detector)
            if fallback_note:
                stats['source'] = 'local-fallback'
                stats['note'] = fallback_note + stats.get('note', '')
            return dict(map=document, stats=stats, detect=detector is not None, source='local-fallback' if fallback_note else 'local')
        if path=='/api/maps/save':
            return self.save_map(data)
        if path=='/api/maps/rename':
            return self.maps.rename_version(data.get('map_id'),data.get('version'),data.get('name'))
        if path=='/api/maps/copy-floor':
            return copy_floor(data['map'],data['floor_id'])
        if path=='/api/maps/validate':
            return validate(data)
        if path=='/api/maps/compile':
            check=validate(data)
            if not check['valid']:
                return dict(validation=check,floors=[])
            return dict(validation=check,floors=[dict(id=f['id'],rectangles=compile_floor(f)) for f in data['floors']])
        if path=='/api/editor/config':
            return self.save_configuration(data)
        if path=='/api/editor/models':
            return self.update_model(data)
        if path=='/api/preview':
            document=data['map']
            check=validate(document)
            if not check['valid']:
                return dict(validation=check,results=[])
            validate_setup(document,data['models'],data['instances'])
            if engine=='zhongyi':
                from .zhongyi_runtime import preview_routes
                return dict(validation=check, results=preview_routes(document,data['models'],data['instances']))
            models={m['id']:m for m in data['models']}
            floors={f['id']:f for f in document['floors']}
            lifts=build_elevators(floors,document.get('elevators'))
            levels={floor:index for index,floor in enumerate(floors)}
            services={o['id']:(f['id'],o) for f in document['floors'] for o in f['objects'] if o['kind']=='service'}
            results=[]
            for instance in data['instances']:
                if not instance.get('enabled',True):
                    continue
                model = models[instance['model_id']]
                planners = {floor:Planner(item,model) for floor,item in floors.items()}
                for service_id,(floor_id,service) in services.items():
                    origin = instance['floor_id']
                    target = service['x'],service['y']
                    row = dict(robot_id=instance['id'], model_id=model['id'], floor_id=floor_id, service_id=service_id)
                    if floor_id==origin:
                        results.append(dict(row,**planners[floor_id].route(instance['pose'][:2],target)))
                        continue
                    route = cross_floor_route(lifts,levels,planners,model,origin,instance['pose'][:2],floor_id,target)
                    if not route:
                        results.append(dict(row,path=[],reason='无可用电梯路线'))
                        continue
                    seconds, _, actions = route
                    segments, shafts = [], []
                    current = origin
                    for action in actions:
                        if isinstance(action,Ride):
                            current = action.destination
                            shafts.append(action.elevator_id)
                            segments.append(dict(floor_id=current,path=action.clearance))
                        else:
                            segments.append(dict(floor_id=current,path=action))
                    results.append(dict(row,path=[],segments=segments,
                                        reason='可达，经 '+ ' → '.join(shafts)+f'，预计 {seconds:.1f} 秒'))
            return dict(validation=check,results=results)
        return None

    def setup(self, data):
        document=next((m for m in self.maps.list() if m['id']==data['map_id'] and m['version']==data['version']),None)
        if document is None:
            raise ValueError('地图版本不可用，请选择可用版本、恢复归档版本或保存新版本')
        validate_setup(document,data['models'],data['instances'])
        return dict(document=document,models=data['models'],instances=data['instances'])
