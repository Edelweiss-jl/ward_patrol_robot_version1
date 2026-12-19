"""HTTP/SSE adapter. Simulation state belongs to Runtime on its worker thread."""
import argparse
import csv
import io
import json
import re
from pathlib import Path
import threading
import time
from queue import Queue, Empty
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse
from ward_patrol.maps.geometry import legacy_map
from ward_patrol.runtime.core import Runtime, DT
from ward_patrol.runtime.editable import EditableRuntime
from ward_patrol_web.workspace import TaskBedConflict, VacantTaskBeds, Workspace
from .census import OccupancyConflict, service_beds
from ward_patrol_web import dstar_api
from ward_patrol_web.zhongyi_runtime import ZhongyiRuntime, validate_patrol, preview_routes
from ward_patrol.runtime.mqtt import SamplingLink


class SimRunner(threading.Thread):
    def __init__(self, mqtt=True, gui=False, workspace=None, engine='editable', mqtt_port=1883):
        super().__init__(daemon=True)
        self.mqtt = mqtt
        self.gui = gui
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.state = {}
        self.error = None
        self.incoming = Queue()
        self.workspace = workspace
        self.engine = engine
        self.mqtt_port = mqtt_port
        self.transport = None
        self.preparation_error = None

    def bind_census(self, core, document):
        if self.workspace:
            core.bed_census = self.workspace.census
            core.bed_locations = service_beds(document)

    def run(self):
        core = link = None
        try:
            output = self.workspace.root/'runs' if self.workspace else 'outputs/runs'
            if self.engine == 'editable':
                core = Runtime(output=output, gui=self.gui, local_sampling=not self.mqtt)
                self.bind_census(core, legacy_map("corridor"))
                core.started = False
                link = SamplingLink(core) if self.mqtt else None
            else:
                self.state = dict(engine='zhongyi', robots=[], tasks=[], events=[])
                if self.mqtt:
                    from .native_mqtt import WardMQTT
                    self.transport = WardMQTT(self.workspace.root, port=self.mqtt_port)
                    self.transport.start()
            self.core = core
            self.ready.set()
            deadline = time.monotonic()
            while not self.stop_event.is_set():
                while True:
                    try:
                        command = self.incoming.get_nowait()
                    except Empty:
                        break
                    if command.get('action') == 'replace_run':
                        if self.transport and self.transport.pending:
                            self.preparation_error = '请等待 MQTT 下发和采样回执后再切换巡查'
                            continue
                        self.preparation_error = None
                        try:
                            replacement = (ZhongyiRuntime(**command['setup'], output=output, census=self.workspace.census, transport=self.transport)
                                           if self.engine == 'zhongyi' else
                                           EditableRuntime(**command['setup'], output=output, gui=self.gui,
                                                           local_sampling=not self.mqtt))
                        except (OSError, ValueError, KeyError, TypeError) as exc:
                            self.preparation_error = str(exc)
                            continue
                        if link:
                            link.bus.close()
                            link = None
                        if core is not None:
                            core.close()
                        core = replacement
                        if self.engine == "editable":
                            self.bind_census(core, core.document)
                        core.started = False
                        self.core = core
                        if self.transport:
                            self.transport.bind(core)
                        elif self.mqtt:
                            link = SamplingLink(core)
                    elif core is not None:
                        core.submit(command)
                        if command.get('action') == 'end_run':
                            break
                if self.transport:
                    self.transport.pump(core)
                if core is None:
                    self.stop_event.wait(DT)
                    deadline = time.monotonic()
                    continue
                if self.gui:
                    import pybullet as bullet
                    keys = bullet.getKeyboardEvents()
                    if keys.get(32,0) & bullet.KEY_WAS_TRIGGERED:
                        core.submit(dict(action='resume' if core.paused or not core.started else 'pause'))
                core.advance()
                if link and not core.ended:
                    link.flush()
                snapshot = core.snapshot()
                if self.workspace and core.started and not core.paused and not core.ended:
                    can_finish = (self.engine == 'zhongyi' and snapshot['tasks']
                                  and all(task['status'] in ('completed', 'cancelled', 'expired') for task in snapshot['tasks'])
                                  and all(robot['status'] == 'parked' for robot in snapshot['robots']))
                    if can_finish or core.step % 30 == 0:
                        self.workspace.submit_queued_editor_tasks(snapshot, core.submit)
                    if can_finish and not core.commands and self.incoming.empty() and not (self.transport and self.transport.pending):
                        core.finish_automatically()
                        snapshot = core.snapshot()
                if self.transport:
                    self.transport.telemetry(snapshot)
                if core.ended:
                    if link:
                        link.bus.close()
                        link = None
                    core.close()
                    core = self.core = None
                with self.lock:
                    self.state = snapshot
                    self.state['mqtt'] = (self.transport.status()['connected'] if self.transport else
                                          bool(link and link.bus.client.is_connected()))
                if core is None:
                    continue
                if self.workspace and core.started and not core.paused and core.step % 15 == 0:
                    self.workspace.incidents.observe(snapshot)
                deadline += DT / core.speed
                delay = deadline-time.monotonic()
                if delay > 0:
                    self.stop_event.wait(delay)
                elif delay < -.5:
                    deadline = time.monotonic()
        except Exception as exc:
            self.error = str(exc)
            self.ready.set()
        finally:
            if link:
                link.bus.close()
            if core:
                core.close()
            if self.transport:
                self.transport.close()

    def submit(self, command):
        command = dict(command)
        command.setdefault('command_id', uuid.uuid4().hex)
        self.incoming.put(command)
        return command['command_id']

    def snapshot(self):
        with self.lock:
            state = dict(self.state, error=self.error, preparation_error=self.preparation_error)
        if self.transport:
            state['mqtt_status'] = self.transport.status()
            state['mqtt'] = state['mqtt_status']['connected']
        return state


class Handler(BaseHTTPRequestHandler):
    def reply(self, data, content_type='application/json; charset=utf-8', status=200, extra_headers=None):
        body = json.dumps(data,ensure_ascii=False).encode() if isinstance(data,(dict,list)) else data
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)))
        path = self.path.partition('?')[0]
        if path.startswith(('/api/bed-census','/api/dstar/')) or path in ('/api/incidents','/api/editor/tasks', '/api/maps', '/api/maps/manage', '/api/archives/tasks',
                    '/api/state', '/api/replay') or path.startswith('/api/csv/'):
            self.send_header('Cache-Control', 'no-store')
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            url = urlparse(self.path)
            if url.path == '/api/learning/report':
                from ward_patrol.zhongyi import deep
                self.reply((deep.MODEL or {}).get("report", {}))
                return
            if url.path == '/api/learning/replay':
                from .training_demo import demo
                query = parse_qs(url.query)
                self.reply(demo(query.get("suite", ["mixed"])[0], query.get("mode", ["combined"])[0]))
                return
            if url.path.startswith('/api/dstar/'):
                self.reply(dstar_api.handle_get(url,self.server.workspace))
                return
            if url.path == '/api/bed-census/history':
                query = parse_qs(url.query)
                self.reply(self.server.workspace.census.history(
                    query.get('key', [''])[0], query.get('revision', [''])[0]))
                return
            if url.path == '/api/bed-census':
                query = parse_qs(url.query)
                workspace = self.server.workspace
                document = workspace.census_map(query.get('map_id', [''])[0], int(query.get('version', ['0'])[0]))
                self.reply(workspace.census.list(document, summary=query.get('summary') == ['1']))
                return
            if url.path == '/api/capabilities':
                runner = self.server.runner
                engine = getattr(runner, 'engine', 'editable')
                transport = runner.transport
                self.reply(dict(engine=engine, mqtt=runner.mqtt,
                                mqtt_connected=(transport.status()['connected'] if transport else bool(runner.snapshot().get('mqtt'))),
                                mqtt_port=transport.port if transport else None))
                return
            if url.path == '/api/run-elevators':
                run_id = parse_qs(url.query).get('run_id', [''])[0]
                if len(run_id)!=32 or any(char not in '0123456789abcdef' for char in run_id):
                    raise ValueError('运行编号无效')
                path = self.server.workspace.root/'runs'/run_id/'elevators.jsonl'
                self.reply(path.read_bytes(), 'application/x-ndjson; charset=utf-8')
                return
            if url.path == '/api/incidents':
                query = parse_qs(url.query)
                self.reply(self.server.workspace.incidents.list(query.get('map_id',[''])[0],
                           self.server.runner,query.get('archived')==['1']))
                return
            if url.path == '/api/editor/tasks':
                query = parse_qs(url.query)
                map_id = query.get('map_id', [''])[0]
                version = int(query.get('map_version', ['0'])[0]) or None
                self.reply(self.server.workspace.editor_tasks(map_id, self.server.runner, version))
                return
            data = self.server.workspace.get(self.path)
            if data is not None:
                self.reply(data)
                return
        except OccupancyConflict as exc:
            self.reply({'error': str(exc)}, status=409)
            return
        except (ValueError, KeyError, OSError) as exc:
            self.reply({'error': str(exc)}, status=400)
            return
        pages = {'/model3d':'model3d.html','/beds':'beds.html','/planner':'planner.html','/':'editor.html','/editor':'editor.html','/monitor':'index.html'}
        if url.path in pages or url.path in ('/model3d.js','/vendor/three.module.js','/vendor/OrbitControls.js','/vendor/echarts-6.0.0.min.js','/bed-overview.js','/bed-overview.css','/beds.js','/beds.css','/bed-map.js','/planner.js','/planner.css','/astar-demo.js','/editor.js', '/ward3d.js', '/ward3d-renderer.js', '/furnishing.js', '/zhongyi-floorplan.js', '/ward-map-scene.js', '/zhongyi-dispatch-camera.js', '/elevators.js', '/ward-shaft-editor.js', '/console.css', '/workbench.js', '/workbench.css', '/vitals.js','/incidents.js'):
            name = pages.get(url.path,url.path[1:])
            mime = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'}[Path(name).suffix] + '; charset=utf-8'
            self.reply(Path(__file__).with_name('static').joinpath(name).read_bytes(), mime)
        elif self.path == '/api/maps/current':
            state = self.server.runner.snapshot()
            run_id = state.get('run_id', '')
            try:
                if not state.get('map_id'):
                    self.reply(legacy_map('corridor'))
                    return
                if len(run_id) != 32 or any(char not in '0123456789abcdef' for char in run_id):
                    raise ValueError('运行编号无效')
                path = self.server.workspace.root/'runs'/run_id/'map.json'
                self.reply(json.loads(path.read_text(encoding='utf-8')))
            except (OSError, ValueError) as exc:
                self.reply({'error': str(exc)}, status=404)
        elif self.path == '/api/state':
            self.reply(self.server.workspace.visible_snapshot(self.server.runner.snapshot()))
        elif self.path == '/api/stream':
            # A tab left open without consuming events must not hold a server
            # thread indefinitely in a socket write.
            self.connection.settimeout(5)
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.send_header('Cache-Control','no-cache')
            self.end_headers()
            try:
                previous = None
                heartbeat = time.monotonic()
                while not self.server.runner.stop_event.is_set():
                    state = self.server.workspace.visible_snapshot(self.server.runner.snapshot())
                    now = time.monotonic()
                    if state != previous:
                        data = json.dumps(state, ensure_ascii=False)
                        self.wfile.write(('data: '+data+'\n\n').encode())
                        self.wfile.flush()
                        previous, heartbeat = state, now
                    elif now-heartbeat >= 2:
                        self.wfile.write(b': heartbeat\n\n')
                        self.wfile.flush()
                        heartbeat = now
                    self.server.runner.stop_event.wait(.1)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        elif self.path.startswith('/api/csv/'):
            state = self.server.workspace.visible_snapshot(self.server.runner.snapshot())
            kind = self.path.rsplit('/',1)[-1]
            rows = state.get('tasks',[]) if kind=='summary' else state.get('events',[])
            if kind=='arrivals':
                rows=[row for row in rows if row['event']=='task_arrived']
            elif kind=='vitals':
                rows=[row for row in rows if row['event']=='vitals_received']
            fields=list(dict.fromkeys(key for row in rows for key in row)) or ['event_id','step','event']
            stream=io.StringIO()
            writer=csv.DictWriter(stream,fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
            self.reply(stream.getvalue().encode('utf-8-sig'),'text/csv; charset=utf-8')
        else:
            self.reply({'error':'not found'},status=404)

    def do_POST(self):
        try:
            length = int(self.headers.get('Content-Length', 0))
            if length > 16000000:
                raise ValueError('请求大小超过 16 MB')
            command = json.loads(self.rfile.read(length))
            if self.path.startswith('/api/dstar/'):
                # 放在"本次巡查已结束"检查之前：路径规划与巡查运行状态无关，
                # 没有启动仿真时也能单独演示。
                self.reply(dstar_api.handle_post(self.path, command, self.server.workspace))
                return
            if self.path == '/api/bed-census':
                workspace = self.server.workspace
                document = workspace.census_map(command.get('map_id'), command.get('version'))
                if workspace._is_template(document) and getattr(self.server.runner,'engine',None)=='zhongyi':
                    raise ValueError('请先保存独立病区地图')
                self.reply(workspace.census.change(document, command))
                return
            if self.path == '/api/incidents':
                case = self.server.workspace.incidents.change(command,self.server.runner)
                transport = getattr(self.server.runner, 'transport', None)
                if transport:
                    transport.incident(case)
                self.reply(case)
                return
            if self.path == '/api/editor/tasks':
                action = command.get('action')
                if action == 'rerun':
                    if 'version' in command:
                        self.reply(self.server.workspace.rerun_task(command, self.server.runner))
                    elif self.server.runner.engine == 'editable':
                        self.reply(self.server.workspace.rerun_editor_task(command, self.server.runner))
                    else:
                        raise ValueError('请指定重新执行的地图版本')
                elif action == 'save':
                    if 'version' not in command['record'] and getattr(self.server.runner,'engine',None)=='zhongyi':
                        self.server.workspace.check_beds(command['record'], (command.get('setup') or {}).get('version'))
                    if getattr(self.server.runner, 'engine', 'editable') == 'zhongyi':
                        record = command['record']
                        validate_patrol(record)
                        if command.get('setup'):
                            setup = self.server.workspace.setup(dict(command['setup'], map_id=record['map_id']))
                            rows = preview_routes(**setup, beds=record['beds'], selected=record['task'].get('robot_id'))
                            reachable = {row['service_id'] for row in rows if row['reachable']}
                            for bed in record['beds']:
                                if bed not in reachable:
                                    reasons = [row['robot_id']+' '+row['reason'] for row in rows if row['service_id']==bed]
                                    raise ValueError('巡检点 '+bed+' 无可用车辆。'+'；'.join(reasons))
                    self.reply(self.server.workspace.save_editor_task(command['record'], self.server.runner))
                elif action == 'delete':
                    self.reply(self.server.workspace.delete_editor_task(command, self.server.runner))
                elif action == 'permanent_delete':
                    self.reply(self.server.workspace.delete_editor_task(command, self.server.runner, permanent=True))
                elif action == 'publish':
                    result = self.server.workspace.publish_editor_tasks(command, self.server.runner)
                    self.reply(result, status=202)
                else:
                    raise ValueError('未知任务操作')
                return
            if self.path == '/api/run':
                setup = self.server.workspace.setup(command)
                identity = self.server.runner.submit(dict(action='replace_run', setup=setup))
                self.reply({'command_id': identity}, status=202)
                return
            if self.path == '/api/preview' and getattr(self.server.runner,'engine','editable')=='zhongyi':
                self.reply(self.server.workspace.post(self.path, command, engine='zhongyi'))
                return
            if self.path == '/api/maps/export-ifc':
                blob = self.server.workspace.export_ifc(command)
                raw = str(command.get('name') or 'map')
                ascii_name = re.sub(r'[^0-9A-Za-z_-]', '_', raw) or 'map'
                self.reply(blob, 'application/octet-stream',
                           extra_headers={'Content-Disposition':
                               f"attachment; filename=\"{ascii_name}.ifc\"; filename*=UTF-8''{quote(raw)}.ifc"})
                return
            data = self.server.workspace.post(self.path, command)
            if data is not None:
                self.reply(data)
                return
            if self.path != '/api/cmd':
                self.reply({'error':'not found'},status=404)
                return
            if self.server.runner.snapshot().get('ended'):
                raise ValueError('本次巡查已结束，请重新准备巡查')
            command_id=self.server.runner.submit(command)
            self.reply({'command_id':command_id},status=202)
        except (TaskBedConflict, VacantTaskBeds) as exc:
            self.reply({'error': str(exc), 'conflicts': exc.conflicts}, status=409)
        except OccupancyConflict as exc:
            self.reply({'error': str(exc)}, status=409)
        except (ValueError,KeyError,TypeError) as exc:
            self.reply({'error':str(exc)},status=400)
        except OSError:
            self.reply({'error':'无法写入工作区，请检查存储状态后重试'},status=500)


def main(argv=None, *, on_ready=None):
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8000)
    parser.add_argument('--mqtt-port',type=int,default=1883,help='内置 MQTT 代理的本机端口')
    parser.add_argument('--no-mqtt',action='store_true',help='在运行进程内模拟体征采样')
    parser.add_argument('--gui',action='store_true')
    parser.add_argument('--engine',choices=('editable','zhongyi'),help='默认使用中医引擎和内置 MQTT，GUI 使用 editable')
    parser.add_argument('--workspace',default='outputs',help='地图配置、任务和运行记录的目录')
    args=parser.parse_args(argv)
    if args.engine is None:
        args.engine = 'editable' if args.gui else 'zhongyi'
    if args.engine=='zhongyi' and args.gui:
        parser.error('中医执行引擎仅支持 Web 仿真')
    workspace=Workspace(args.workspace)
    runner=SimRunner(not args.no_mqtt,args.gui,workspace=workspace,engine=args.engine,mqtt_port=args.mqtt_port)
    runner.start()
    runner.ready.wait(15)
    if runner.error or not runner.ready.is_set():
        raise RuntimeError(runner.error or 'simulation startup timed out')
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    server.daemon_threads=True
    server.runner=runner
    server.workspace=workspace
    url = f'http://127.0.0.1:{server.server_port}'
    print(url, flush=True)
    try:
        if on_ready:
            on_ready(url)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop_event.set()
        server.server_close()
        runner.join(5)

if __name__=='__main__':
    main()
