'use strict';

(() => {
  const dialog = $('astarDemo');
  const mapCanvas = $('astarCanvas');
  const context = mapCanvas.getContext('2d');
  const robotSelect = $('astarRobot');
  const goalSelect = $('astarGoal');
  const stepButton = $('astarStep');
  const playButton = $('astarPlay');
  const resetButton = $('astarReset');
  const status = $('astarStatus');
  const costs = $('astarCosts');
  const colors = {current:'#ffd44d', opened:'#a9ddff', closed:'#829bb0', path:'#16824f'};
  const objects = {wall:'#596e7d', bed:'#d7e1e7', furniture:'#aabac7',
    forbidden:'#f4d9dc', one_way:'#f8ead2', single_lane:'#e6e8f3',
    elevator:'#c0c7df', parking:'#d0dfec'};

  let map, robots, models, level, robot, goal, rectangles, live;
  let trace, index = 0, current, frontier = new Map(), explored = [];
  let timer = null, request = 0;

  const gridKey = node => node.join(',');
  const finished = () => trace && index === trace.steps.length;

  function draw() {
    const width = mapCanvas.width, height = mapCanvas.height;
    context.fillStyle = '#eaf1f5';
    context.fillRect(0, 0, width, height);
    if (!level) return;
    const scale = Math.min((width - 50) / level.width, (height - 48) / level.height);
    const point = ([x, y]) => [width / 2 + x * scale, height / 2 - y * scale];
    const [left, top] = point([-level.width / 2, level.height / 2]);
    context.fillStyle = '#fff';
    context.fillRect(left, top, level.width * scale, level.height * scale);
    context.strokeStyle = '#b7c8d4';
    context.strokeRect(left, top, level.width * scale, level.height * scale);

    const rectangle = object => {
      context.save();
      context.translate(...point([object.x, object.y]));
      context.rotate(-(object.rotation || 0) * Math.PI / 180);
      context.fillStyle = objects[object.kind];
      context.fillRect(-object.width * scale / 2, -object.height * scale / 2,
        object.width * scale, object.height * scale);
      context.restore();
    };
    for (const object of level.objects) {
      if (['one_way','forbidden','single_lane','elevator','parking'].includes(object.kind)) rectangle(object);
    }
    for (const object of rectangles) rectangle(object);

    if (trace) {
      const size = trace.resolution * scale;
      const cell = ([x, y]) => {
        const [cx, cy] = point([x * trace.resolution, y * trace.resolution]);
        context.fillRect(cx - size / 2, cy - size / 2, size, size);
      };
      context.fillStyle = colors.closed;
      for (const node of explored) cell(node);
      context.fillStyle = colors.opened;
      for (const node of frontier.values()) cell(node);
      if (current) {
        context.fillStyle = colors.current;
        cell(current.node);
      }
      if (finished() && trace.path.length) {
        context.beginPath();
        context.moveTo(...point(trace.path[0]));
        for (const node of trace.path.slice(1)) context.lineTo(...point(node));
        context.lineWidth = 3;
        context.lineJoin = 'round';
        context.lineCap = 'round';
        context.strokeStyle = colors.path;
        context.stroke();
      }
    }

    const marker = (position, text, fill) => {
      const [x, y] = point(position);
      context.beginPath();
      context.arc(x,y,5,0,Math.PI*2);
      context.fillStyle = fill;
      context.fill();
      context.font = '600 12px system-ui';
      context.textAlign = x > width - 140 ? 'right' : 'left';
      const offset = context.textAlign === 'right' ? -9 : 9;
      context.strokeStyle = '#fff';
      context.lineWidth = 3;
      context.strokeText(text,x+offset,y-8);
      context.fillText(text,x+offset,y-8);
    };
    if (robot) marker(robot.xy, '起点 ' + robot.id, '#17578b');
    if (goal) marker([goal.x, goal.y], '终点 ' + (goal.name || goal.id), '#98445e');
  }

  function updateControls() {
    const canAdvance = !!trace?.steps.length && !finished();
    stepButton.disabled = !canAdvance || timer !== null;
    playButton.disabled = !canAdvance;
    playButton.textContent = timer === null ? '播放' : '暂停';
    resetButton.disabled = !trace || !index;
  }

  function stop() {
    if (timer !== null) window.clearInterval(timer);
    timer = null;
  }

  function render() {
    costs.textContent = current
      ? `g 已走 ${current.g.toFixed(2)} m · h 估计剩余 ${current.h.toFixed(2)} m · f = g + h = ${current.f.toFixed(2)} m`
      : 'g 已走 — · h 估计剩余 — · f 总估计 —';
    if (trace) {
      const label = level.name || level.id;
      status.textContent = finished()
        ? `${label} · 已扩展 ${index} 个节点 · ${trace.path.length ? '已找到路径' : trace.reason}`
        : `${label} · 已扩展 ${index} / ${trace.steps.length} 个节点 · ${frontier.size} 个待检查`;
    }
    updateControls();
    draw();
  }

  function reset() {
    stop();
    index = 0;
    current = null;
    explored = [];
    frontier = new Map((trace?.initial || []).map(node => [gridKey(node), node]));
    render();
  }

  function advance() {
    if (!trace || finished()) return;
    if (current) explored.push(current.node);
    current = trace.steps[index++];
    frontier.delete(gridKey(current.node));
    for (const node of current.opened) frontier.set(gridKey(node), node);
    if (finished()) stop();
    render();
  }

  async function loadTrace() {
    const pending = ++request;
    goal = level?.objects.find(object => object.id === goalSelect.value && object.kind === 'service');
    trace = null;
    reset();
    if (!robot || !goal) {
      status.textContent = !robot
        ? (live ? '当前没有位于楼层内、可作为起点的机器人。' : '请先在车队中配置一台启用的机器人。')
        : '本层没有关联病床的床旁服务点。';
      return;
    }
    status.textContent = '正在记录 A* 搜索过程…';
    try {
      const result = await api('/api/maps/astar-trace', {map, floor_id:level.id, start:robot.xy,
        model:models.get(robot.model_id), service_id:goal.id});
      if (pending !== request || !dialog.open) return;
      trace = result;
      rectangles = result.rectangles;
      reset();
    } catch (error) {
      if (pending !== request || !dialog.open) return;
      status.textContent = error.status === 404
        ? '当前 Web 服务尚未加载 A* 演示接口。请在本次巡查结束后重启 Web 服务，再刷新页面。'
        : `加载 A* 搜索过程失败：${error.message}`;
    }
  }

  function selectRobot() {
    robot = robots.find(item => item.id === robotSelect.value);
    level = map.floors.find(item => item.id === robot?.floor_id) || floor();
    rectangles = compiled.find(item => item.id === level.id)?.rectangles
      || level.objects.filter(item => ['wall','bed','furniture'].includes(item.kind));
    const services = level.objects.filter(item => item.kind === 'service' && item.bed_id);
    goalSelect.replaceChildren(...services.map(item => new Option(item.name || item.id, item.id)));
    goalSelect.disabled = !robot || !services.length;
    void loadTrace();
  }

  $('openAstarDemo').addEventListener('click', () => {
    if (!documentMap || !configuration) {
      status.textContent = '地图或车队配置还未加载，请确认工作台已连接后重新打开演示。';
      return;
    }
    map = documentMap;
    models = new Map(configuration.models.map(model => [model.id, model]));
    live = !replay && !!state?.map_id && viewingCurrentRun();
    robots = (live ? state.robots || [] : configuration.instances
      .filter(instance => instance.enabled !== false && instance.parking_id)
      .map(instance => ({...instance, xy:instance.pose?.slice(0,2)})))
      .filter(item => models.has(item.model_id) && map.floors.some(level => level.id === item.floor_id)
        && Array.isArray(item.xy) && item.xy.length === 2 && item.xy.every(Number.isFinite));
    if (!live && !robots.length && models.size) {
      const model = configuration.models[0];
      robots = map.floors.flatMap(level=>level.objects.filter(o=>o.kind==='parking'&&!o.charger).map(o=>({
        id:'演示 · '+model.name+' · '+level.id+' / '+o.id, model_id:model.id, floor_id:level.id, xy:[o.x,o.y]
      })));
    }
    robotSelect.replaceChildren(...robots.map(item => new Option(
      item.id + ' · ' + (map.floors.find(level => level.id === item.floor_id).name || item.floor_id), item.id)));
    robotSelect.disabled = !robots.length;
    const currentFloorRobot = robots.find(item => item.floor_id === floor().id);
    if (currentFloorRobot) robotSelect.value = currentFloorRobot.id;
    selectRobot();
  });
  robotSelect.onchange = selectRobot;
  goalSelect.onchange = loadTrace;
  stepButton.onclick = advance;
  playButton.onclick = () => {
    if (timer !== null) {
      stop();
      updateControls();
      return;
    }
    if (!trace || finished()) return;
    timer = window.setInterval(advance, 85);
    advance();
  };
  resetButton.onclick = reset;
  dialog.addEventListener('close', () => {
    request++;
    stop();
  });
})();
