/* D* Lite 演示页交互：画布渲染 + 与后端 /api/dstar/* 的增量重规划交互。
 *
 * 页面只做三件事：
 *   1. 把后端给的栅格画出来（障碍/路径/起终点/机器人）；
 *   2. 把用户在画布上的操作翻译成"新增障碍 / 机器人前进"这两类增量事件；
 *   3. 把后端返回的扩展节点数、耗时等指标显示出来，直观看出"没有整图重搜"。
 */
const $ = (id) => document.getElementById(id);
const canvas = $('grid');
const ctx = canvas.getContext('2d');

const state = {
  cells: [],          // 二维数组，true 表示障碍
  cols: 0,
  rows: 0,
  resolution: 0.25,
  origin: [0, 0],
  gridData: null,     // 原样回传给后端的栅格（rows 字符串数组）
  start: null,        // [row, col]
  goal: null,
  robot: null,
  path: [],           // 格子路径
  points: [],         // 世界坐标：每个格子中心连成的折线
  session: null,
  compare: false,
  cruise: null,
  paint: null,
  meta: { kind: 'demo' },
};

/* ------------------------------------------------------------------ 通信 */
async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({ error: '响应不是合法 JSON' }));
  if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
  return data;
}

function status(text, isError = false) {
  const bar = $('status');
  bar.textContent = text;
  bar.classList.toggle('error', isError);
}

/* ------------------------------------------------------------------ 场景 */
function applyGrid(scene) {
  state.gridData = scene.map;
  state.cells = scene.map.rows.map((line) => Array.from(line, (ch) => ch === '1'));
  state.rows = scene.map.row_count;
  state.cols = scene.map.cols;
  state.resolution = scene.map.resolution;
  state.origin = scene.map.origin;
  state.start = scene.start;
  state.goal = scene.goal;
  state.meta = { kind: scene.kind || 'demo', model_id: scene.model_id,
                 map_id: scene.map_id, version: scene.version, floor_id: scene.floor_id,
                 clearance: scene.clearance };
}

async function loadScene() {
  const source = $('source').value;
  let query = '/api/dstar/scene?kind=demo';
  if (source === 'map') {
    const mapId = $('map-id').value;
    const floorId = $('floor-id').value;
    if (!mapId) throw new Error('地图库为空，请先在"地图编辑"里保存一张地图');
    query = `/api/dstar/scene?kind=map&map_id=${encodeURIComponent(mapId)}`
          + `&version=${encodeURIComponent($('map-id').selectedOptions[0].dataset.version)}`
          + `&floor_id=${encodeURIComponent(floorId)}`
          + `&resolution=${$('resolution').value}&model_id=${$('model-id').value}`;
  }
  const scene = await api(query);
  applyGrid(scene);
  await planNow();
}

/* 把画布当前的方格还原成栅格 JSON：这样"设起点/终点"重新规划时，
 * 用户已经涂上的障碍不会丢；而"重置场景"会重新拉取干净地图。 */
function currentGridData() {
  return {
    ...state.gridData,
    rows: state.cells.map((line) => line.map((blocked) => (blocked ? '1' : '0')).join('')),
  };
}

async function planNow() {
  const body = {
    map: currentGridData(),
    start: state.start,
    goal: state.goal,
    name: state.gridData.name,
    ...state.meta,
  };
  const data = await api('/api/dstar/plan', body);
  applyResponse(data);
  status(`场景：${data.grid.cols}×${data.grid.rows} 格 · ${data.grid.resolution} 米/格`
       + ` · 会话 ${data.session_id}`);
}

function applyResponse(data) {
  state.session = data.session_id;
  state.robot = data.start;
  state.path = data.path;
  // 画完整格子路径（不画抽稀后的折线）：路径贴着可行格中心，
  // 一眼就能看出它是"绕开障碍格"走出来的，而不是穿墙直连。
  state.points = data.points || [];
  // 注意：不要用 path[0] 覆盖 state.start —— path[0] 是机器人当前位置，
  // 起点标记应当停在本轮规划的出发点，这样机器人走远后仍能看出"从哪出发"。
  renderMetrics(data);
  renderLog(data);
  draw();
}

function renderMetrics(data) {
  const stats = data.stats || {};
  const pathCells = data.path ? data.path.length : 0;
  const metres = (stats.path_cost || 0) * state.resolution;
  const expanded = stats.expanded === undefined ? 0 : stats.expanded;

  $('m-expanded').textContent = `${expanded} 个`;
  $('m-expanded').className = expanded === 0 ? 'good' : (expanded > 400 ? 'warn' : '');
  $('m-split').textContent = stats.move_expanded === undefined && stats.obstacle_expanded === undefined
    ? '—'
    : `${stats.move_expanded || 0} / ${stats.obstacle_expanded || 0}`;
  $('m-ms').textContent = `${(stats.ms || 0).toFixed(2)} ms`;
  $('m-replans').textContent = `${stats.replans || 0} 次`;
  $('m-path').textContent = pathCells ? `${pathCells} 格 · ${metres.toFixed(1)} m` : '无可用路径';
  $('m-state').textContent = data.reached ? '已到达目标点' : (pathCells ? '行进中' : '不可达');
  $('m-state').className = data.reached ? 'good' : (pathCells ? '' : 'warn');

  const hasBaseline = Boolean(data.baseline);
  $('row-baseline').hidden = !hasBaseline;
  $('row-saving').hidden = !hasBaseline;
  if (hasBaseline) {
    $('m-astar').textContent = `${data.baseline.expanded} 个 · ${data.baseline.ms.toFixed(2)} ms`;
    const saving = data.saving === null || data.saving === undefined
      ? null : Math.round(data.saving * 100);
    $('m-saving').textContent = saving === null ? '—'
      : (saving >= 0 ? `${saving}%` : `多 ${-saving}%（大范围封路）`);
    $('m-saving').className = saving !== null && saving > 0 ? 'good' : 'warn';
  }
}

function renderLog(data) {
  const list = $('log');
  list.replaceChildren();
  (data.history || []).slice().reverse().forEach((entry) => {
    const item = document.createElement('li');
    const time = document.createElement('strong');
    time.textContent = `${entry.at.toFixed(2)}s `;
    item.append(time, document.createTextNode(entry.text));
    list.append(item);
  });
}

/* ------------------------------------------------------------------ 画布 */
function cellSize() {
  return Math.min(canvas.width / state.cols, canvas.height / state.rows);
}

function cellToCanvas(row, col, size) {
  return [col * size, (state.rows - 1 - row) * size];
}

function worldToCanvas(x, y, size) {
  const col = (x - state.origin[0]) / state.resolution;
  const row = (y - state.origin[1]) / state.resolution;
  return [(col + 0.5) * size, (state.rows - row - 0.5) * size];
}

function pointerCell(event) {
  const bounds = canvas.getBoundingClientRect();
  const size = cellSize();
  const px = (event.clientX - bounds.left) * canvas.width / bounds.width;
  const py = (event.clientY - bounds.top) * canvas.height / bounds.height;
  const col = Math.floor(px / size);
  const row = state.rows - 1 - Math.floor(py / size);
  if (row < 0 || row >= state.rows || col < 0 || col >= state.cols) return null;
  return [row, col];
}

function draw() {
  const size = cellSize();
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = '#fbfdfe';
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  // 障碍格
  ctx.fillStyle = '#294b56';
  for (let row = 0; row < state.rows; row += 1) {
    for (let col = 0; col < state.cols; col += 1) {
      if (state.cells[row][col]) ctx.fillRect(col * size, (state.rows - 1 - row) * size, size, size);
    }
  }

  // 网格线：格子太小时省略，避免糊成一片
  if (size >= 6) {
    ctx.strokeStyle = '#e6eef0';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let col = 0; col <= state.cols; col += 1) {
      ctx.moveTo(col * size + .5, 0);
      ctx.lineTo(col * size + .5, state.rows * size);
    }
    for (let row = 0; row <= state.rows; row += 1) {
      ctx.moveTo(0, row * size + .5);
      ctx.lineTo(state.cols * size, row * size + .5);
    }
    ctx.stroke();
  }

  // 路径
  if (state.points && state.points.length > 1) {
    ctx.strokeStyle = '#1a8f83';
    ctx.lineWidth = Math.max(2, size * .35);
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.beginPath();
    state.points.forEach((point, index) => {
      const [x, y] = worldToCanvas(point[0], point[1], size);
      if (index === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  // 起点画成绿色空心圈、终点画成红色圆环；机器人是白色实心圆。
  // 起点与机器人常常同格，空心设计让两者叠在一起也看得清。
  const circle = (cell, radius, fill, stroke, width) => {
    if (!cell) return;
    const [x, y] = cellToCanvas(cell[0], cell[1], size);
    ctx.beginPath();
    ctx.arc(x + size / 2, y + size / 2, radius, 0, Math.PI * 2);
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    ctx.lineWidth = width;
    ctx.strokeStyle = stroke;
    ctx.stroke();
  };
  circle(state.goal, Math.max(4, size * .42), '#f3d7cf', '#c4553f', 2);
  circle(state.start, Math.max(5, size * .48), null, '#2f7d4f', Math.max(1.5, size * .14));
  circle(state.robot, Math.max(3, size * .3), '#ffffff', '#116c65', Math.max(2, size * .16));
}

/* --------------------------------------------------------------- 增量事件 */
async function updateRobot(cell) {
  const data = await api('/api/dstar/update', {
    session_id: state.session,
    robot: cell,
    compare: state.compare,
  });
  applyResponse(data);
  if (data.reached) {
    stopCruise();
    status(`已到达目标点 · 累计扩展 ${data.stats.total_expanded} 个节点`);
  }
}

async function changeObstacles(add, remove) {
  if (!state.session) return;
  if (!add.length && !remove.length) return;
  try {
    const data = await api('/api/dstar/update', {
      session_id: state.session,
      obstacles: add,
      remove,
      compare: state.compare,
    });
    applyResponse(data);
  } catch (error) {
    // 例如障碍盖住了终点：把画布上的乐观修改撤回来，并提示原因
    add.forEach(([row, col]) => { state.cells[row][col] = false; });
    remove.forEach(([row, col]) => { state.cells[row][col] = true; });
    draw();
    status(error.message, true);
  }
}

function step() {
  if (!state.session) return;
  if (!state.path || state.path.length <= 1) {
    stopCruise();
    status('没有可执行路径：请移动起点/终点或清除障碍', true);
    return;
  }
  updateRobot(state.path[1]).catch((error) => {
    stopCruise();
    status(error.message, true);
  });
}

function startCruise() {
  if (state.cruise) return;
  state.cruise = setInterval(step, 260);
  $('cruise').textContent = '暂停巡航';
}

function stopCruise() {
  if (!state.cruise) return;
  clearInterval(state.cruise);
  state.cruise = null;
  $('cruise').textContent = '连续巡航';
}

function randomObstacle() {
  if (!state.path || state.path.length < 6) {
    status('路径太短，先展开一段再试', true);
    return;
  }
  // 在机器人前方 4~12 格的路径上随机挑 2~3 格，模拟"边走边发现障碍"
  const ahead = state.path.slice(4, 13).filter(([row, col]) => !(row === state.goal[0] && col === state.goal[1]));
  if (!ahead.length) return;
  const count = Math.min(ahead.length, 2 + Math.floor(Math.random() * 2));
  const chosen = [];
  const pool = ahead.slice();
  while (chosen.length < count && pool.length) {
    const index = Math.floor(Math.random() * pool.length);
    const cell = pool.splice(index, 1)[0];
    if (chosen.some(([r, c]) => r === cell[0] && c === cell[1])) continue;
    chosen.push(cell);
    state.cells[cell[0]][cell[1]] = true;
  }
  draw();
  changeObstacles(chosen, []);
}

/* ------------------------------------------------------------------ 交互 */
canvas.addEventListener('pointerdown', (event) => {
  const cell = pointerCell(event);
  if (!cell) return;
  const tool = $('tool').value;
  // 设起点/终点是"点一下"的操作，由 pointerup 处理，不要顺手涂障碍
  if (tool === 'start' || tool === 'goal') return;
  const erase = tool === 'erase' || event.shiftKey;
  state.paint = { mode: erase ? 'erase' : 'add', add: new Map(), remove: new Map() };
  canvas.setPointerCapture(event.pointerId);
  paintCell(cell);
});

canvas.addEventListener('pointermove', (event) => {
  if (!state.paint) return;
  const cell = pointerCell(event);
  if (cell) paintCell(cell);
});

canvas.addEventListener('pointerup', async (event) => {
  const tool = $('tool').value;
  const cell = pointerCell(event);
  if (tool === 'start' || tool === 'goal') {
    if (!cell) return;
    if (state.cells[cell[0]][cell[1]]) { status('起点/终点不能放在障碍里', true); return; }
    if (tool === 'start') state.start = cell; else state.goal = cell;
    try {
      await planNow();
      status(`已按新的${tool === 'start' ? '起点' : '终点'}重新规划`);
    } catch (error) { status(error.message, true); }
    return;
  }
  const paint = state.paint;
  state.paint = null;
  if (!paint) return;
  await changeObstacles([...paint.add.values()], [...paint.remove.values()]);
});

canvas.addEventListener('pointercancel', () => { state.paint = null; });

function paintCell(cell) {
  const paint = state.paint;
  if (!paint) return;
  const [row, col] = cell;
  if (row === state.goal[0] && col === state.goal[1]) return;   // 终点不许涂抹
  const blocked = state.cells[row][col];
  const key = row * state.cols + col;
  if (paint.mode === 'add') {
    if (blocked || paint.add.has(key)) return;
    paint.add.set(key, cell);
    paint.remove.delete(key);
    state.cells[row][col] = true;
  } else {
    if (!blocked || paint.remove.has(key)) return;
    paint.remove.set(key, cell);
    paint.add.delete(key);
    state.cells[row][col] = false;
  }
  draw();
}

/* ------------------------------------------------------------------ 按钮 */
$('step').onclick = step;
$('cruise').onclick = () => (state.cruise ? stopCruise() : startCruise());
$('random-obstacle').onclick = randomObstacle;
$('reset').onclick = async () => {
  stopCruise();
  try {
    await loadScene();
    status('场景已重置：障碍清空，重新建立规划会话');
  } catch (error) { status(error.message, true); }
};
$('compare-toggle').onclick = () => {
  state.compare = !state.compare;
  const button = $('compare-toggle');
  button.setAttribute('aria-pressed', String(state.compare));
  button.textContent = state.compare ? '关闭 A* 对照' : '开启 A* 对照';
  if (!state.compare) {
    $('row-baseline').hidden = true;
    $('row-saving').hidden = true;
  }
};

$('source').onchange = () => {
  $('map-options').hidden = $('source').value !== 'map';
};

$('map-id').onchange = () => {
  const option = $('map-id').selectedOptions[0];
  fillFloors(option ? JSON.parse(option.dataset.floors) : []);
};

$('load').onclick = async () => {
  stopCruise();
  try { await loadScene(); } catch (error) { status(error.message, true); }
};

function fillFloors(floors) {
  const select = $('floor-id');
  select.replaceChildren();
  floors.forEach((floor) => {
    const option = document.createElement('option');
    option.value = floor.id;
    option.textContent = `${floor.name}（${floor.width}×${floor.height} m）`;
    select.append(option);
  });
}

async function initMaps() {
  try {
    const data = await api('/api/dstar/maps');
    const mapSelect = $('map-id');
    mapSelect.replaceChildren();
    (data.maps || []).forEach((map) => {
      const option = document.createElement('option');
      option.value = map.id;
      option.dataset.version = map.version;
      option.dataset.floors = JSON.stringify(map.floors || []);
      option.textContent = `${map.name} · v${map.version}`;
      mapSelect.append(option);
    });
    const modelSelect = $('model-id');
    modelSelect.replaceChildren();
    (data.models || []).forEach((model) => {
      const option = document.createElement('option');
      option.value = model.id;
      option.textContent = model.name;
      modelSelect.append(option);
    });
    if (mapSelect.options.length) fillFloors(JSON.parse(mapSelect.selectedOptions[0].dataset.floors));
  } catch (error) {
    status(`地图库不可用，仅演示场景可用：${error.message}`, true);
  }
}

(async function boot() {
  try {
    await initMaps();
    await loadScene();
  } catch (error) {
    status(`加载失败：${error.message}`, true);
  }
})();
