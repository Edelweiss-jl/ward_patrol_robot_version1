// 在没有真实浏览器的前提下，把 editor.js 里"纯函数"部分抠出来跑一遍。
// 只验证本次改动的逻辑（重新执行的可用性判定、编号下拉/新建、事件中文名），
// 不做 DOM 渲染断言——真正的页面交互由人工/浏览器验收。
'use strict';
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');
const path = require('path');

const source = fs.readFileSync(path.join(__dirname, '../ward_patrol_web/static/editor.js'), 'utf8');

// 只取需要的片段：从"事件中文名"到 groupTaskVisits 结束
function slice(startMarker, endMarker) {
  const from = source.indexOf(startMarker);
  const to = source.indexOf(endMarker, from);
  assert.ok(from >= 0, '找不到片段起点 ' + startMarker);
  assert.ok(to > from, '找不到片段终点 ' + endMarker);
  return source.slice(from, to);
}

const context = vm.createContext({console, Number, JSON, Map, Set, Math, Object, Error, String, Boolean});
const combined = [
  slice('const taskQueueStatus=', 'async function rerunSavedTask'),
  slice('function groupTaskVisits(', 'function taskVisitStates('),
  slice('const sceneKindLabels=', 'function updateSceneObstacleHint()')
].join('\n');
// vm 里每段 const 只活在当次脚本的作用域里，统一跑一次再显式导出
vm.runInContext(combined + '\nglobalThis.__api={eventLabels,sceneKindLabels,taskCanRerun,' +
  'groupTaskVisits,sceneObstacleEntries,findSceneObstacle,nextSceneObstacleId};', context);
Object.assign(context, context.__api);

// ---------------------------------------------------------------- 重新执行
context.replay = false;
context.matchesCurrentMapRun = () => true;
context.state = {ended: false, started: true};
const record = {id: 'PATROL-20260101-0001', status: 'published', map_id: 'ward'};
assert.strictEqual(context.taskCanRerun(record, [{task: {status: 'completed'}}]), true, '已完成的任务应可重新执行');
assert.strictEqual(context.taskCanRerun(record, [{task: {status: 'cancelled'}}]), true, '已取消的任务应可重新执行');
assert.strictEqual(context.taskCanRerun(record, [{task: {status: 'assigned'}}]), false, '正在执行的任务不能重跑');
assert.strictEqual(context.taskCanRerun({...record, status: 'queued'}, []), false, '还在队列里的任务不能重跑');
assert.strictEqual(context.taskCanRerun({...record, archived: true}, []), false, '已归档任务不能重跑');
context.state = {ended: true, started: true};
assert.strictEqual(context.taskCanRerun(record, []), true, '巡查结束后仍可重新排队，等下次准备巡查执行');
context.state = {ended: false, started: true};
context.matchesCurrentMapRun = () => false;
assert.strictEqual(context.taskCanRerun(record, []), true, '没有进行中的巡查时也可以先重新排队');
assert.ok(context.taskRerunHint(record, true).includes('准备巡查'), '提示里要说清楚要等下次准备巡查');
context.matchesCurrentMapRun = () => true;

// ---------------------------------------------------------------- 事件中文名
assert.strictEqual(context.eventLabels.obstacle_pushed, '推车搬运移开');
assert.strictEqual(context.eventLabels.obstacle_negotiated, '行人交涉让行');
assert.strictEqual(context.eventLabels.task_resumed, '任务从断点恢复');

// ---------------------------------------------------------------- 重新执行后的分组
context.state = {
  task_specs: {
    T1: {patrol_id: 'PATROL-20260101-0001'},
    T2: {patrol_id: 'PATROL-20260101-0001'},
    T3: {patrol_id: 'PATROL-20260101-0001#1'},
    T4: {patrol_id: 'PATROL-20260101-0002'}
  },
  tasks: [
    {task_id: 'T1', status: 'completed'},
    {task_id: 'T2', status: 'completed'},
    {task_id: 'T3', status: 'pending'},
    {task_id: 'T4', status: 'assigned'}
  ]
};
const groups = context.groupTaskVisits(true);
// vm 里造出来的数组属于另一个 realm，deepStrictEqual 会因原型不同而失败，统一转成字符串比
const ids = value => JSON.stringify(Array.from(value));
assert.strictEqual(ids([...groups.keys()].sort()), JSON.stringify(['PATROL-20260101-0001', 'PATROL-20260101-0002']));
assert.strictEqual(ids(groups.get('PATROL-20260101-0001').map(item => item.task.task_id)), JSON.stringify(['T3']),
  '同一份任务只认最新一轮，上一轮的已完成不能混进来');
assert.strictEqual(groups.get('PATROL-20260101-0002').length, 1);

// ---------------------------------------------------------------- 障碍编号
context.state = {
  dynamic_obstacles: [
    {id: 'cart-1', kind: 'cart', floor_id: 'F1', xy: [1, 2], size: [.65, .55, .9]},
    {id: 'person-2', kind: 'person', floor_id: 'F1', xy: [3, 4], size: [.35, .35, 1.55]}
  ],
  road_closures: [{id: 'closure-1', floor_id: 'F2', x: 0, y: 0, width: 1, height: 2}]
};
const entries = context.sceneObstacleEntries();
assert.strictEqual(ids(entries.map(item => item.id)), JSON.stringify(['cart-1', 'person-2', 'closure-1']));
assert.strictEqual(entries[2].size[0], 1, '封路要把宽深映射成 size');
assert.strictEqual(context.findSceneObstacle('person-2').kind, 'person');
assert.strictEqual(context.findSceneObstacle('nope'), null);
assert.strictEqual(context.nextSceneObstacleId('cart'), 'cart-2', '新编号要避开已占用的');
assert.strictEqual(context.nextSceneObstacleId('person'), 'person-1');
assert.strictEqual(context.nextSceneObstacleId('closure'), 'closure-2');

console.log('Editor rerun-button, obstacle-id picker, and event labels passed.');
