import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import time
import unittest

from tests.test_native_charging import charging_map
from ward_patrol.maps.geometry import DEFAULT_MODELS
from ward_patrol_web.workspace import Workspace
from ward_patrol_web.census import service_beds
from ward_patrol_web.native_mqtt import WardMQTT, LocalBroker
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime
from ward_patrol_vitals_mqtt.vitals_mqtt.mqtt_bus import MqttBus


class NativeMqttTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            self.port = sock.getsockname()[1]
        self.ws = Workspace(root)
        self.gateway = WardMQTT(root, self.port)
        self.gateway.start()
        self.addCleanup(self.gateway.close)
        self.messages = []
        observer = MqttBus(self.gateway.sampling.config,'independent-observer')
        observer.subscribe('#')
        observer.client.on_message = lambda _,__,m: self.messages.append((m.topic, json.loads(m.payload)))
        observer.connect()
        self.addCleanup(observer.close)
        self.observer = observer
        doc = self.ws.save_map(charging_map())
        self.key = service_beds(doc)['F1-bed-service']
        self.patient = self.ws.census.change(doc,dict(action='admit',key=self.key,
            patient=dict(name='demo',age_months=360,sex='unknown')))['patient']
        instance = dict(id='R1',model_id='small',floor_id='F1',parking_id='F1-parking',battery_percent=20)
        self.core = ZhongyiRuntime(doc, DEFAULT_MODELS, [instance], root/'runs',self.ws.census,self.gateway)
        self.addCleanup(self.core.close)
        self.gateway.bind(self.core)

    def tick(self):
        self.gateway.pump(self.core)
        self.core.advance()
        if self.core.step % 15 == 0:
            self.gateway.telemetry(self.core.snapshot())

    def until(self, condition, timeout=10):
        end = time.monotonic()+timeout
        while not condition() and time.monotonic()<end:
            self.tick()
            time.sleep(.005)
        self.assertTrue(condition(),self.gateway.status())

    def test_dispatch_and_receipt_over_tcp(self):
        command = dict(action='publish_patrols',command_id='c1',run_id=self.core.run_id,
            records=[dict(id='P1',count=1,task=dict(service='dwell',robot_id='R1'),beds=['F1-bed-service'])])
        self.core.submit(command)
        self.assertFalse(self.core.specs)
        self.until(lambda: bool(self.core.specs))
        self.assertIsNone(self.core.sampler)
        self.observer.publish('robot/R1/task',dict(phase='submit',command=command,transport_id='bad'),1)
        self.core.submit(dict(action='resume'))
        for _ in range(5000):
            self.tick()
            if self.core.samples:
                break
        self.until(lambda: any(topic.endswith('/vitals') for topic,_ in self.messages))
        self.assertEqual(len(self.core.specs),1)
        history=self.ws.census.history(self.key,self.patient['revision'])
        self.assertEqual(len(history),1)
        seen={topic for topic,_ in self.messages}
        self.assertTrue({'robot/R1/task','robot/R1/heartbeat','robot/R1/battery','robot/R1/pose',
                         'robot/R1/lidar','ward/patrol/bed/arrival','ward/patrol/bed/status',
                         'bed/F1-bed-service/vitals'} <= seen,seen)
        self.assertTrue(any(t.startswith('elevator/') and data['phase']=='moving' for t,data in self.messages))
        self.assertTrue(any(t.endswith('/battery') and data['status']=='charging' for t,data in self.messages))
        receipt=next(d for t,d in self.messages if t.endswith('/bed/status'))
        self.assertFalse(self.core.accept_sample(receipt))
        self.assertTrue(self.gateway.status()['robots']['R1'])
        self.core._emit('task_blocked',reason='test')
        self.gateway.telemetry(self.core.snapshot())
        self.until(lambda:any(t=='ward/alerts' and d['kind']=='task_blocked' for t,d in self.messages))

    def test_reconnect_and_retry(self):
        bus = self.gateway
        bus.broker.close()
        self.until(lambda:not bus.status()['connected'])
        self.core.submit(dict(action='publish_patrols',run_id=self.core.run_id,command_id='c',
            records=[dict(id='P1',count=1,task=dict(service='dwell'),beds=['F1-bed-service'])]))
        self.tick()
        self.assertFalse(self.core.specs)
        bus.broker=LocalBroker(self.port)
        bus.broker.start()
        self.until(lambda:bus.status()['connected'] and bool(self.core.specs),15)
        self.assertEqual(bus.status()['pending'],0)
        self.assertEqual(len(self.core.specs),1)
