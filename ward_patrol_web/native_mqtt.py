"""Loopback MQTT for the native ward simulator. Only the worker changes run state."""
import asyncio
import json
from collections import deque
from queue import Queue, Empty
import threading
import time
from urllib.parse import quote
from uuid import uuid4

from ward_patrol.runtime.broker import local_broker
from ward_patrol.runtime.mqtt import SamplingService
from ward_patrol.vitals import load_config
from ward_patrol.vitals.mqtt_bus import MqttBus
from ward_patrol.vitals.protocol import loads


RECEIPT_TIMEOUT = 15


class LocalBroker:
    def __init__(self, port):
        self.port = port
        self.ready = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        async def run():
            self.loop = asyncio.get_running_loop()
            self.done = asyncio.Event()
            broker = local_broker(self.port)
            await broker.start()
            self.ready.set()
            try:
                await self.done.wait()
            finally:
                await broker.shutdown()
        try:
            asyncio.run(run())
        except Exception as exc:
            self.error = exc
            self.ready.set()

    def start(self):
        self.thread.start()
        if not self.ready.wait(6) or self.error:
            raise RuntimeError(f'本机 MQTT 端口 {self.port} 无法启动，请检查端口占用') from self.error

    def close(self):
        if self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.done.set)
            self.thread.join(5)


def segment(value):
    return quote(str(value), safe='')


class WardMQTT:
    """A console, fleet receiver and sampling service using separate TCP connections."""
    def __init__(self, root, port=1883):
        cfg = load_config()
        cfg['broker'].update(host='127.0.0.1', port=port, keepalive=10)
        self.topics = cfg['topics']
        self.port = port
        self.broker = LocalBroker(port)
        self.sampling = SamplingService(cfg, root/'vitals'/'samples.jsonl', authorize=self._authorized)
        self.console = MqttBus(cfg, 'ward-console')
        self.fleet = MqttBus(cfg, 'ward-fleet')
        self.buses = (self.console, self.fleet, self.sampling.bus)
        self.inbox = Queue()
        self.lock = threading.Lock()
        self.history = deque(maxlen=20)
        self.seen = {}
        self.low_battery = set()
        self.received = 0
        self.run_id = None
        self.pending = {}
        self.cursor = 0
        self.last_step = -1
        self.last_beat = 0
        self.fleet.subscribe('robot/+/task', 1)
        self.fleet.client.on_message = self._task
        for topic in ('robot/+/heartbeat', 'robot/+/pose', 'robot/+/lidar', 'robot/+/battery',
                      'robot/+/task', 'elevator/+/status', 'bed/+/vitals', 'ward/alerts',
                      self.topics['arrival'], self.topics['status'], self.topics['liveness']):
            self.console.subscribe(topic, 0 if topic.endswith(('/pose','/lidar','/battery')) else 1)
        self.console.client.on_message = self._receive
        for bus in self.buses:
            bus.client.reconnect_delay_set(1, 4)
            bus.client.max_queued_messages_set(1024)

    def start(self):
        self.broker.start()
        try:
            for bus in self.buses:
                bus.connect(timeout=3)
        except Exception:
            self.close()
            raise

    def close(self):
        for bus in reversed(self.buses):
            bus.close()
        self.broker.close()

    def _authorized(self, data):
        token = data.get('transport_id')
        entry = self.pending.get(token) if isinstance(token, str) else None
        return bool(entry and entry[0] == self.topics['arrival'] and
                    data == dict(entry[1], transport_id=token))

    def incident(self, case):
        # Do not publish patient details, free text or the name of the reporter.
        self.console.publish('ward/alerts',dict(kind='incident',id=case['id'],
            run_id=case.get('run_id'),map_id=case['map_id'],bed_id=case['bed'],
            status=case['status']),qos=1)

    def _task(self, client, userdata, msg):
        data = loads(msg.payload)
        if data and data.get('phase') == 'submit' and not msg.retain:
            self.inbox.put((msg.topic, data))

    def _receive(self, client, userdata, msg):
        data = loads(msg.payload)
        if not data:
            return
        if msg.topic == self.topics['status'] and not msg.retain:
            self.inbox.put((msg.topic, data))
        with self.lock:
            self.received += 1
            self.history.appendleft(dict(topic=msg.topic, at=time.strftime('%H:%M:%S'), qos=msg.qos))
            if msg.topic.endswith('/heartbeat') and data.get('run_id') == self.run_id:
                identity = data.get('robot_id')
                if isinstance(identity, str) and identity in self.seen:
                    self.seen[identity] = time.monotonic() if data.get('online') else 0

    def status(self):
        now = time.monotonic()
        with self.lock:
            return dict(port=self.port, connected=all(bus.client.is_connected() for bus in self.buses),
                        console=self.console.client.is_connected(), fleet=self.fleet.client.is_connected(),
                        sampler=self.sampling.bus.client.is_connected(), received=self.received,
                        robots={key:bool(at and now-at < 6) for key, at in self.seen.items()},
                        recent=list(self.history), pending=len(self.pending))

    def bind(self, core):
        self.pending.clear()
        self.low_battery.clear()
        self.run_id = core.run_id
        self.cursor, self.last_step, self.last_beat = 0, -1, 0
        with self.lock:
            self.seen = dict.fromkeys(core.aliases.values(), 0)

    def enqueue(self, topic, data):
        # Use JSON wire types so tuples cannot prevent matching a legitimate echo.
        now = time.monotonic()
        self.pending[uuid4().hex] = [topic, json.loads(json.dumps(data)), now - 2, now + RECEIPT_TIMEOUT]

    def dispatch(self, command):
        # Only accept an exact echo of a command created by this workbench.
        robots = {r['task'].get('robot_id') for r in command['records']}
        target = next(iter(robots)) if len(robots)==1 else None
        self.enqueue('robot/'+segment(target or 'auto')+'/task',
                     dict(phase='submit', command=command, run_id=self.run_id))

    def sample(self, request):
        self.enqueue(self.topics['arrival'], request)

    def pump(self, core):
        now = time.monotonic()
        if now-self.last_beat >= 2:
            self.last_beat = now
            if self.sampling.bus.client.is_connected():
                self.sampling.bus.publish(self.topics['liveness'], dict(online=True, service='sampling'), qos=0)
            if core and self.fleet.client.is_connected():
                for key in core.aliases.values():
                    self.fleet.publish(f'robot/{segment(key)}/heartbeat',
                                       dict(run_id=core.run_id,robot_id=key,online=True),qos=0)
        for _ in range(256):
            try:
                topic, data = self.inbox.get_nowait()
            except Empty:
                break
            token = data.get('transport_id')
            if not core or not isinstance(token,str) or token not in self.pending:
                continue
            expected, payload, _, _ = self.pending[token]
            if topic == self.topics['status']:
                cached = self.sampling.results.get(payload.get('sample_id'))
                if expected != self.topics['arrival'] or data != cached or not core.accept_sample(data):
                    continue
            elif topic==expected and data == dict(payload, transport_id=token):
                core.commands.append(payload['command'])
            else:
                continue
            del self.pending[token]
        for token, entry in list(self.pending.items()):
            topic, payload, sent, deadline = entry
            if now >= deadline:
                del self.pending[token]
                core.mqtt_delivery_failed(payload, 'MQTT 回执超时')
                continue
            if now-sent < 2:
                continue
            bus = self.fleet if topic == self.topics['arrival'] else self.console
            if bus.client.is_connected() and not bus.publish(topic,dict(payload,transport_id=token),qos=1).rc:
                entry[2] = now

    def cancel_pending(self, core):
        for token in list(self.pending):
            _, payload, _, _ = self.pending.pop(token)
            core.mqtt_delivery_failed(payload, '巡查已结束，未收到 MQTT 回执')

    def telemetry(self, snapshot):
        base = dict(run_id=snapshot['run_id'], step=snapshot['step'])
        bus = self.fleet
        if not bus.client.is_connected():
            return
        for ev in snapshot['events'][self.cursor:]:
            kind = ev['event']
            robot = ev.get('robot_id')
            if kind=='vitals_received':
                result = ev['payload']
                data = dict(base, robot_id=robot, bed_id=result['bed_id'], sample_id=result['sample_id'],
                            vitals=result['vitals'], status=result['verdict']['status'])
                bus.publish('bed/'+segment(result['bed_id'])+'/vitals',data,qos=1)
                if result['verdict'].get('abnormal'):
                    bus.publish('ward/alerts',dict(data,kind='vitals'),qos=1)
            elif kind in ('task_blocked','command_rejected','受阻','暂停巡检','vitals_skipped'):
                bus.publish('ward/alerts',dict(base,kind=kind,robot_id=robot,reason=ev.get('reason')),qos=1)
            elif robot and kind in ('task_assigned','task_completed'):
                spec = snapshot['task_specs'].get(ev['task_id'],{})
                bus.publish('robot/'+segment(robot)+'/task',dict(base,phase=kind, robot_id=robot,
                            task_id=ev['task_id'],bed_id=spec.get('bed_id')),qos=1)
        self.cursor = len(snapshot['events'])
        if self.last_step == snapshot['step'] and not snapshot['ended']:
            return
        if snapshot['step'] % 15 and not snapshot['ended']:
            return
        self.last_step = snapshot['step']
        for robot in snapshot['robots']:
            prefix = 'robot/'+segment(robot['id'])+'/'
            info = dict(base,robot_id=robot['id'],floor_id=robot['floor_id'])
            if robot['battery_percent'] <= robot['safety_battery_percent']:
                if robot['id'] not in self.low_battery:
                    self.low_battery.add(robot['id'])
                    bus.publish('ward/alerts',dict(info,kind='low_battery',percent=robot['battery_percent']),qos=1)
            else:
                self.low_battery.discard(robot['id'])
            bus.publish(prefix+'pose',dict(info,xy=robot['xy'],yaw=robot['yaw'],status=robot['status']),qos=0)
            bus.publish(prefix+'battery',dict(info,percent=robot['battery_percent'],charger=robot['charger'],
                        status=robot['status'],reserve=robot['safety_battery_percent']),qos=0)
            bus.publish(prefix+'lidar',dict(info,scan=snapshot['perception'][robot['id']]['scan']),qos=0)
            if snapshot['ended']:
                bus.publish(prefix+'heartbeat',dict(info,online=False),qos=1)
        for lift in snapshot['elevators']:
            bus.publish('elevator/'+segment(lift['id'])+'/status',dict(base,**lift),qos=1)
