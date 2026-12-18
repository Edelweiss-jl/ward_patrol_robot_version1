"""Persist bedside issues and gate closure on a real, completed reinspection."""
from datetime import datetime, timezone
import json
from uuid import uuid4


def _stamp():
    return datetime.now(timezone.utc).isoformat()


def _text(data, key, label):
    value = data.get(key)
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 500:
        raise ValueError(f'请填写{label}（最多 500 字）')
    return value.strip()


def _log(case, status, action, note, actor):
    case['status'] = status
    case['history'].append(dict(at=_stamp(), action=action, note=note, actor=actor))
    case['revision'] = len(case['history'])


def _new(map_id, bed, label, note, actor, **source):
    case = dict(id=uuid4().hex, map_id=map_id, bed=bed, label=label, history=[], **source)
    _log(case, 'open', '上报', note, actor)
    return case


class Incidents:
    def __init__(self, workspace):
        self.workspace = workspace
        self.path = workspace.root/'incidents.json'
        self.waits = {}
        self.reported = set()
        self.run = None

    def _read(self):
        return json.loads(self.path.read_text(encoding='utf-8')) if self.path.exists() else {}

    def observe(self, state):
        """Called by the simulation thread. Measure timeout in simulated seconds."""
        if not state.get('map_id') or not state.get('run_id'):
            return
        if self.run != state['run_id']:
            self.run = state['run_id']
            self.reported.clear()
            self.waits.clear()
        robots = {robot['id']:robot for robot in state.get('robots', [])}
        for visit in state.get('tasks', []):
            key = visit['task_id']
            robot = robots.get(visit.get('robot_id'), {})
            waiting = robot.get('task_id') == key and robot.get('status') in (
                'waiting_elevator','waiting_elevator_exit','riding_elevator')
            now = state.get('elapsed', state.get('step',0)/60)
            if not waiting:
                self.waits.pop(key, None)
            if visit['status'] in ('blocked','expired','failed'):
                reason = visit.get('reason') or ('任务超时' if visit['status']=='expired' else '巡检受阻，请检查路线')
            elif waiting and now-self.waits.setdefault(key,now) >= 60:
                reason = '候梯或乘梯已达 60 仿真秒，请检查电梯和出口'
            else:
                continue
            if key in self.reported:
                continue
            source = state.get('task_specs',{}).get(key,{}).get('patrol_id')
            bed = visit['bed_id']
            with self.workspace.lock:
                cases = self._read()
                task = self.workspace._task_records().get(source,{})
                labels = dict(zip(task.get('beds',[]),task.get('bed_labels',[])))
                case = _new(state['map_id'],bed,labels.get(bed,bed),reason,'系统',
                            run_id=self.run, patrol_id=source, robot_id=visit.get('robot_id'))
                cases[case['id']] = case
                self.workspace._write_json(self.path,cases)
                self.reported.add(key)

    def list(self, map_id, runner, archived=False):
        with self.workspace.lock:
            cases = [c for c in self._read().values() if (c['status']=='archived') == archived
                     and (archived or c['map_id']==map_id)]
            if any(c['status']=='checking' for c in cases):
                tasks = {t['id']:t for t in self.workspace.editor_tasks(map_id,runner)}
                for case in cases:
                    if case['status']=='checking':
                        task = tasks.get(case['check_id'],{})
                        case.update(ready=task.get('completed',False), error=task.get('error'),
                                    check_run=task.get('run_id'), visits=task.get('visit_states',[]))
            return sorted(cases,key=lambda c:c['history'][-1]['at'],reverse=True)

    def change(self, data, runner):
        actor = _text(data,'actor','经办人')
        action = data['action']
        note = _text(data,'note','说明') if action not in ('dispatch','archive') else ''
        ws = self.workspace
        with ws.lock:
            cases = self._read()
            if action=='report':
                document = next((m for m in ws.maps.list() if m['id']==data['map_id']
                                 and m['version']==data['version']),None)
                if not document:
                    raise ValueError('请先选择已保存的病区地图')
                labels = {o['id']:f["name"]+' / '+(o.get('name') or o['id']) for f in document['floors']
                          for o in f['objects'] if o['kind']=='service'}
                bed = data['bed']
                if bed not in labels:
                    raise ValueError('请选择当前地图中的床位')
                state = runner.snapshot()
                run = state.get('run_id') if state.get('map_id')==data['map_id'] and state.get('map_version')==data['version'] else None
                case = _new(data['map_id'],bed,labels[bed],note,actor,run_id=run)
                cases[case['id']] = case
            else:
                case = cases.get(data['id'])
                if not case or case['map_id']!=data['map_id'] or case['revision']!=data.get('revision'):
                    raise ValueError('记录已更新，请刷新后重试')
                status = case['status']
                if status=='open' and action=='accept':
                    _log(case,'handling','接单',note,actor)
                elif status=='handling' and action=='resolve':
                    _log(case,'resolved','完成整改',note,actor)
                    case['request'] = uuid4().hex
                elif status=='resolved' and action=='dispatch':
                    state = runner.snapshot()
                    if state.get('ended') or state.get('map_id')!=case['map_id'] or state.get('map_version')!=data['version']:
                        raise ValueError('请先准备当前病区巡查')
                    if not any(o['id']==case['bed'] and o['kind']=='service' for m in ws.maps.list()
                               if m['id']==case['map_id'] and m['version']==data['version']
                               for f in m['floors'] for o in f['objects']):
                        raise ValueError('当前地图版本缺少原巡检点')
                    if getattr(runner,'engine',None)=='zhongyi':
                        ws.check_beds(dict(map_id=case['map_id'],beds=[case['bed']]), data['version'])
                    task = ws.save_editor_task(dict(map_id=case['map_id'],request_id=case['request'],
                        beds=[case['bed']],bed_labels=[case['label']],count=1,period=0,
                        task=dict(service='dwell',duration=1,content='异常复检',priority=1),
                        notes='关联异常 '+case['id']),runner)
                    case['check_id'] = task['id']
                    _log(case,'checking','发起复检',task['id'],actor)
                elif status=='checking' and action in ('pass','fail'):
                    task = next((t for t in ws.editor_tasks(case['map_id'],runner) if t['id']==case['check_id']),None)
                    if action=='pass' and (not task or not task['completed']):
                        raise ValueError('复检任务尚未完成，不能通过')
                    case['check_run'] = task.get('run_id') if task else None
                    _log(case,'verified' if action=='pass' else 'handling',
                         '复检通过' if action=='pass' else '退回整改',note,actor)
                elif status=='verified' and action=='archive':
                    _log(case,'archived','归档','',actor)
                else:
                    raise ValueError('当前阶段不允许此操作')
            ws._write_json(self.path,cases)
            return case
