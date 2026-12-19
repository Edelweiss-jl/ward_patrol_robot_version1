"""Expose the Zhongyi bedside engine through the workbench snapshot contract."""
from collections import deque
from datetime import datetime, timezone
from ward_patrol_web.census import service_beds
from ward_patrol.runtime.vitals import SimulatedVitals
from ward_patrol.vitals import load_config
from pathlib import Path
import json
import re
from uuid import uuid4

from ward_patrol.runtime.perception import sensor_settings
from ward_patrol.zhongyi.lidar import RangeSensor, moving_bodies
from ward_patrol.zhongyi import learning, deep
from ward_patrol.zhongyi.pathfinding import coordinates, ride_steps
from ward_patrol.zhongyi.ward import WardEngine
from ward_patrol.zhongyi.charging import TICK_SECONDS


def validate_patrol(record):
    task = record.get('task', {})
    if (task.get('service') != 'dwell' or record.get('count') != 1 or task.get('release')
            or task.get('deadline') is not None or task.get('capabilities') or record.get('period')):
        raise ValueError('当前中医引擎只接收一次性、无截止时间的床旁停留巡检。')


def create_fleet(engine, models, instances):
    catalog = {model['id']: model for model in models}
    for item in instances:
        if item.get('enabled', True):
            model = catalog[item['model_id']]
            identity = engine.create_robot(item['floor_id'], item['parking_id'],
                                           item.get('battery_percent', 100),
                                           item.get('safety_battery_percent', 20), model,
                                           item.get('parking_charge_percent',50))
            yield identity, item, model


def preview_routes(document, models, instances, beds=None, selected=None):
    engine = WardEngine(document, ':memory:')
    try:
        aliases = {key:item['id'] for key,item,_ in create_fleet(engine,models,instances)}
        floors = document['floors']
        results = []
        for robot in engine.simulation.state['robots']:
            alias = aliases[robot['id']]
            if selected and alias != selected:
                continue
            for bed in beds or sorted(engine.services):
                if bed not in engine.services:
                    raise ValueError('巡检点不属于当前病区')
                floor = engine.nav.objects[bed]['floor']
                row = dict(robot_id=alias, model_id=robot['model']['id'], service_id=bed,
                           floor_id=floors[floor-1]['id'], path=[], reachable=False)
                results.append(row)
                try:
                    path = engine.check_trip(robot, bed)
                except ValueError as error:
                    row.update(reason=str(error))
                    continue
                segments = []
                for point, lift in [(robot['home'],None), *path]:
                    level = floors[point[0]-1]
                    if not segments or lift:
                        segments.append(dict(floor_id=level['id'],path=[]))
                    x,y = coordinates(point)
                    segments[-1]['path'].append([x-level['width']/2,level['height']/2-y])
                row.update(reachable=True, reason='可往返' + (f" · 乘梯 {len(segments)-1} 次" if len(segments)>1 else ''))
                if len(segments)==1:
                    row['path'] = segments[0]['path']
                else:
                    row['segments'] = segments
        return results
    finally:
        engine.close()


class ZhongyiRuntime:
    tick_seconds = TICK_SECONDS
    sim_ticks_per_step = round(60 * tick_seconds)

    def __init__(self, document, models, instances, output, census=None, transport=None):
        self.document = document
        self.run_id = uuid4().hex
        self.directory = Path(output)/self.run_id
        self.directory.mkdir(parents=True)
        self.engine = WardEngine(document, self.directory/'zhongyi.sqlite3')
        self.aliases = {}
        self.robot_models = {}
        self.range_sensors = {}
        try:
            for identity, item, model in create_fleet(self.engine, models, instances):
                self.aliases[identity] = item['id']
                self.robot_models[identity] = model
                self.range_sensors[identity] = RangeSensor(identity, sensor_settings(model['sensors']))
        except Exception:
            self.engine.close()
            raise
        self.step = 0
        self.started = self.paused = self.ended = False
        self.speed = 1
        self.commands = deque()
        self.events = []
        self.specs = {}
        self.census = census
        self.locations = service_beds(document)
        self.stays = {}
        self.samples = {}
        self.requested_sample_jobs = set()
        self.transport = transport
        self.sampler = SimulatedVitals(load_config()) if census and not transport else None
        self.event_cursor = 0
        (self.directory/'map.json').write_text(json.dumps(document, ensure_ascii=False), encoding='utf-8')
        (self.directory/'input.json').write_text(json.dumps(dict(map_id=document['id'],
            map_version=document['version'], models=models, instances=instances), ensure_ascii=False), encoding='utf-8')
        self._emit('run_created')

    def _display_detail(self, detail):
        if not detail:
            return detail
        return re.sub(r"AMR-[0-9]+", lambda match: self.aliases.get(match[0], match[0]), detail)

    def _emit(self, event, **data):
        row = dict(event=event, event_id=len(self.events)+1, step=self.step,
                   sim_time=self.step/60, run_id=self.run_id, **data)
        self.events.append(row)
        with (self.directory/'events.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False)+'\n')

    def submit(self, command):
        if self.transport and command.get('action')=='publish_patrols':
            self.transport.dispatch(command)
        else:
            self.commands.append(command)

    def _publish(self, command):
        records = command['records']
        if command.get('run_id') not in (None, self.run_id):
            raise ValueError('巡查运行已切换。')
        prepared = []
        for record in records:
            task = record['task']
            validate_patrol(record)
            selected = task.get('robot_id')
            identity = next((key for key, alias in self.aliases.items() if alias==selected), None)
            if selected and not identity:
                raise ValueError('指定车辆不存在。')
            for index, bed in enumerate(record['beds']):
                if index in record.get('skip_visits', ()):
                    continue
                if bed not in self.engine.services:
                    raise ValueError('床旁巡检点不存在。')
                stay = None
                if self.census and bed in self.locations:
                    status, stay, _ = self.census.sampling_context(self.locations[bed])
                    if status == 'vacant':
                        raise ValueError(f'{bed} 已空床，请重新登记或移除该巡检点')
                failures = []
                for robot in self.engine.simulation.state['robots']:
                    if identity and robot['id'] != identity:
                        continue
                    try:
                        self.engine.check_trip(robot, bed)
                        break
                    except ValueError as error:
                        failures.append(f"{self.aliases[robot['id']]} {error}")
                else:
                    raise ValueError(f"{bed} 无可用车辆。" + '；'.join(failures))
                prepared.append((record['id'], index, bed, identity, task, stay))
        for patrol, index, bed, identity, task, stay in prepared:
            job = self.engine.queue(f'{patrol}:{index}', bed, robot_id=identity,
                                    priority=max(1,min(3,2+task.get('priority',0))),
                                    dwell_ticks=max(0,round(task.get('duration',0)/self.tick_seconds)))
            self.specs[str(job)] = dict(task, patrol_id=patrol, visit_index=index, bed_id=bed)
            self.stays[str(job)] = stay
        for record in records:
            self._emit('patrol_created', patrol_id=record['id'],
                       visit_task_ids=[job for job, spec in self.specs.items() if spec['patrol_id']==record['id']])

    def mqtt_delivery_failed(self, payload, reason):
        command = payload.get('command')
        if command:
            self._emit('command_rejected', command_id=command['command_id'],
                       action='publish_patrols', reason=reason)
            return
        sample_id = payload['sample_id']
        sample = self.samples.get(sample_id)
        if sample and not sample['accepted'] and not sample.get('skipped'):
            sample['skipped'] = True
            self._emit('vitals_skipped', task_id=payload['task_id'], robot_id=payload['robot_id'],
                       sample_id=sample_id, reason=reason)

    def finish_automatically(self):
        self.ended = True
        self._emit('run_completed', reason='所有巡检任务已结束，机器人已停稳，体征请求已处理。')

    def advance(self):
        while self.commands:
            command = self.commands.popleft()
            action = command.get('action')
            try:
                if self.ended:
                    raise ValueError('巡查已结束。')
                if action=='resume':
                    self.started, self.paused = True, False
                elif action=='pause':
                    self.paused = True
                elif action=='end_run':
                    if self.transport:
                        self.transport.cancel_pending(self)
                    self.ended = True
                elif action=='set_speed' and command.get('speed') in (1,2,4,8):
                    self.speed = command['speed']
                elif action=='set_drive_speed':
                    if command.get('run_id') != self.run_id or self.ended:
                        raise ValueError('巡查运行已切换或结束。')
                    self.engine.set_drive_speed(command.get('speed'))
                elif action=='set_learning':
                    if command.get('run_id') != self.run_id or self.ended:
                        raise ValueError('巡查运行已切换或结束。')
                    self.engine.set_learning(command['dispatch'], command['avoidance'], command.get('heads', []))
                elif action in ('random_obstacle','upsert_obstacle','remove_obstacle'):
                    if command.get('run_id') != self.run_id or self.ended:
                        raise ValueError('巡查运行已切换或结束。')
                    key = command.get('id')
                    kind = command.get('kind')
                    if action!='random_obstacle' and (not isinstance(key,str) or not key.strip() or len(key)>32):
                        raise ValueError('请填写有效编号')
                    if action=='remove_obstacle':
                        self.engine.edit_scene('remove',identity=key)
                    elif kind not in ('cart','person'):
                        raise ValueError('请选择行人或推车')
                    elif action=='random_obstacle':
                        level = self.engine.levels[command['floor_id']] if command.get('floor_id') else None
                        self.engine.edit_scene(kind,level)
                    else:
                        level = self.engine.levels[command['floor_id']]
                        floor = self.document['floors'][level-1]
                        location = command['x']+floor['width']/2, floor['height']/2-command['y']
                        self.engine.edit_scene(kind,level,key,location)
                elif action=='publish_patrols':
                    self._publish(command)
                else:
                    raise ValueError('当前中医引擎不支持此操作。')
                self._emit('command_applied', command_id=command.get('command_id'), action=action)
            except (ValueError, KeyError, TypeError) as error:
                self._emit('command_rejected', command_id=command.get('command_id'), action=action, reason=str(error))
        if not self.started or self.paused or self.ended:
            return
        self.step += 1
        if self.step % self.sim_ticks_per_step:
            return
        self.engine.advance()
        self._observe_ranges()
        names = {'派车':'task_assigned','进梯':'elevator_departed','出梯释放':'elevator_released',
                 '到站':'task_arrived','完成':'task_completed','受阻':'task_blocked'}
        for row in self.engine.conn.execute('SELECT * FROM robot_events WHERE id>? ORDER BY id',(self.event_cursor,)):
            self.event_cursor = row['id']
            self._emit(names.get(row['kind'],row['kind']), task_id=str(row['job_id']) if row['job_id'] else None,
                       robot_id=self.aliases.get(row['robot']), reason=self._display_detail(row['detail']))
            if row['kind']=='到站' and row['job_id']:
                self._sample(str(row['job_id']), self.aliases.get(row['robot']))
        with (self.directory/'snapshots.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(self.snapshot(), ensure_ascii=False)+'\n')

    def _sample(self, job, robot):
        spec = self.specs.get(job)
        if not self.census or not spec or spec['bed_id'] not in self.locations or job in self.requested_sample_jobs:
            return
        self.requested_sample_jobs.add(job)
        bed = spec['bed_id']
        status, stay, profile = self.census.sampling_context(self.locations[bed])
        if not stay or stay != self.stays[job]:
            self._emit('vitals_skipped', task_id=job, robot_id=robot, reason='未确认入住或入住已变更')
            return
        seq = len(self.samples) + 1
        sample_id = f'{self.run_id}-S{seq}'
        request = dict(sample_id=sample_id, seq=seq, source='task', run_id=self.run_id, task_id=job,
                       robot_id=robot, bed_id=bed, sim_time=self.step/60, bed_status=status, profile=profile)
        self.samples[sample_id] = dict(request=request, accepted=False, result=None)
        if self.transport:
            self.transport.sample(request)
            self._emit('vitals_requested',task_id=job,robot_id=robot,sample_id=sample_id)
        else:
            self.accept_sample(self.sampler.sample(request))

    def accept_sample(self, result):
        identity = result.get('sample_id')
        sample = self.samples.get(identity) if isinstance(identity, str) else None
        if not sample or sample['accepted'] or sample.get('skipped'):
            return False
        request = sample['request']
        if any(result.get(k)!=v for k,v in request.items()):
            return False
        if not isinstance(result.get('vitals'),dict) or not isinstance(result.get('verdict'),dict) or not result['verdict'].get('status'):
            return False
        job, robot, bed = request['task_id'], request['robot_id'], request['bed_id']
        _, stay, profile = self.census.sampling_context(self.locations[bed])
        if not stay or stay!=self.stays[job] or profile!=request['profile']:
            sample['skipped'] = True
            self._emit('vitals_skipped',task_id=job,robot_id=robot,reason='等待回执期间入住资料已变更')
            return True
        result = dict(request, vitals=result['vitals'], verdict=result['verdict'])
        sample.update(accepted=True, result=result)
        self._emit('vitals_received', task_id=job, robot_id=robot, payload=result, stay_id=stay,
                   transport='mqtt' if self.transport else 'local',
                   patrol_id=self.specs[job]['patrol_id'], sampled_at=datetime.now(timezone.utc).isoformat())
        self.census.record_sample(self.events[-1])
        return True

    def _observe_ranges(self):
        state = self.engine.simulation.state
        for robot in state['robots']:
            self.range_sensors[robot['id']].update_pose(robot)
        movers = moving_bodies(state['robots'], self.robot_models, self.range_sensors,
                               [*state['blocks'], *state.get('pedestrians', {}).values()])
        for robot in state['robots']:
            if robot.get('lift'):
                continue
            identity, level = robot['id'], robot['point'][0]
            shapes = [('solid', item) for item in self.engine.nav.for_robot(robot).solids[level]]
            shapes.extend((kind,item) for kind,item in movers.get(level, ()) if item.id != identity)
            self.range_sensors[identity].observe(self.step, shapes, self.document['floors'][level-1])

    def _xy(self, point):
        floor = self.document['floors'][point[0]-1]
        x,y = coordinates(point)
        return [x-floor['width']/2,floor['height']/2-y]

    def snapshot(self):
        native = self.engine.simulation.state
        states = {'queued':'pending','running':'assigned'}
        tasks = [dict(task_id=str(row['id']),bed_id=row['destination'],status=states.get(row['status'],row['status']),
                      robot_id=self.aliases.get(row['robot']),reason=self._display_detail(row['reason']))
                 for row in self.engine.conn.execute('SELECT * FROM robot_jobs ORDER BY id')]
        floors = self.document['floors']
        robots = []
        chargers = {key: dict(id=key, floor_id=floors[site['floor']-1]['id'], **site['charger'],
                              phase='free', robot_id=None) for key, site in self.engine.nav.chargers.items()}
        for robot in native['robots']:
            level = robot['point'][0]
            model = self.robot_models[robot['id']]
            lift = robot.get('lift')
            dock = robot.get('dock')
            if dock:
                chargers[dock['id']].update(phase=dock['phase'], robot_id=self.aliases[robot['id']])
            robots.append(dict(id=self.aliases[robot['id']],floor_id=floors[level-1]['id'],xy=self._xy(robot['point']),
                               path=[self._xy(point) for point, link in robot['path'] if point[0]==level and not link],
                               charger=dock, charge_wait=robot.get('charge_wait'),
                               parking_charge_percent=robot.get('parking_charge_percent',50),
                               parking_id=robot.get('parking_id'),
                               status='riding_elevator' if lift else 'blocked' if robot['blocked'] else 'waiting_elevator' if robot['status']=='候梯' else
                               'exiting_elevator' if robot.get('exiting') else 'waiting' if robot['status'] in ('让行等待','交通等待') else
                               dock['phase'] if dock else 'returning' if robot.get('waiting_home') and robot['path'] else 'waiting_charge' if robot.get('charge_wait') else 'moving' if robot['job'] or robot['path'] else 'parked',
                               elevator_id=lift['id'] if lift else None, color=[.2,.55,.64],
                               yaw=-self.range_sensors[robot['id']].yaw, model_id=model['id'],
                               appearance=model.get('appearance'), width=model['width'],length=model['length'],
                               decision=robot.get('decision') if native.get('tick', 0)-robot.get('decision', {}).get('tick', -20)<12 else None,
                               replan=robot.get('replan'), battery_percent=round(robot['battery'],3),safety_battery_percent=robot['safety_battery'],
                               task_id=str(robot['job']) if robot['job'] else None))
        lifts = [dict(id=identity,name=self.engine.nav.lifts[identity]['code'],
                      floor_id=None if lift['owner'] and lift['remaining'] else floors[lift['floor']-1]['id'],
                      origin_floor_id=floors[lift['entry'][0]-1]['id'] if lift['entry'] else None,
                      progress=1-lift['remaining']/ride_steps(lift['entry'],lift['exit']) if lift['entry'] else None,
                      mode='fault' if lift['offline'] else 'enabled',phase='moving' if lift['remaining'] else 'idle',
                      waiting_robot_ids=[self.aliases[wait['robot']] for wait in lift['queue']],
                      occupant_robot_ids=[self.aliases[rider] for rider in lift['riders']],
                      passenger_id=lift.get('passenger'),
                      blocked_exit_floors=[],
                      service_floor_ids=[floors[n-1]['id'] for n in self.engine.nav.lifts[identity]['stops']],
                      destination_floor_id=floors[lift['exit'][0]-1]['id'] if lift['exit'] else None)
                 for identity,lift in native['lifts'].items()]
        observations = {self.aliases[identity]:dict(scan=sensor.scan,
            decision='模拟测距', free=[],occupied=[],cell_size=.2)
            for identity,sensor in self.range_sensors.items()}
        carts = [dict(id=key,kind='cart',floor_id=floors[point[0]-1]['id'],xy=self._xy(point),size=[.6,.6,.9])
                 for key,point in native.get('carts',{}).items()]
        carts.extend(dict(id=key,kind='person',floor_id=floors[point[0]-1]['id'],xy=self._xy(point),size=[.6,.6,1.7])
                     for key,point in native.get('pedestrians',{}).items())
        for item in carts:
            walker = native.get('walkers',{}).get(item['id'])
            if walker:
                item.update(status=walker['status'],heading=walker.get('heading',0),
                            target_floor_id=floors[walker['target']-1]['id'] if walker.get('target') else None)
        for lift in lifts:
            if lift['passenger_id']:
                carts.append(dict(id=lift['passenger_id'],kind='person',status='乘梯中',floor_id=None,
                                  elevator_id=lift['id'],target_floor_id=lift['destination_floor_id'],
                                  xy=[0,0],size=[.6,.6,1.7]))
        return dict(chargers=list(chargers.values()),dynamic_obstacles=carts,perception=observations,engine='zhongyi',run_id=self.run_id,map_id=self.document['id'],map_version=self.document['version'],
                    step=self.step,elapsed=self.step/60,started=self.started,paused=self.paused,ended=self.ended,
                    learning=dict(available=bool(learning.VALUES), deep_available=bool(deep.MODEL),
                                  heads=native.get('deep', []), stats={key:dict(item, last=self._display_detail(item['last']))
                                  for key,item in native.get('deep_stats', {}).items()}, **native.get('learning', {})),
                    drive_speed=native.get('drive_speed',2),speed=self.speed,robots=robots,elevators=lifts,tasks=tasks,task_specs=dict(self.specs),
                    events=list(self.events),beds={},samples=dict(self.samples), census_enabled=self.census is not None,
                    bed_revisions=self.census.revisions(self.locations) if self.census and self.samples else {})

    def close(self):
        try:
            (self.directory/'snapshot.json').write_text(json.dumps(self.snapshot(),ensure_ascii=False),encoding='utf-8')
        finally:
            self.engine.close()
