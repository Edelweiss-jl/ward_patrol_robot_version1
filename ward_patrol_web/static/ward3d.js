'use strict';

(() => {
  const panel = $('ward3d');
  const viewport = panel.closest('.viewport');
  const walkFloor = $('walkFloor');
  const screen = $('ward3dCanvas');
  const status = $('ward3dStatus');
  const keys = new Set();
  const motion = new Set(['w', 'a', 's', 'd']);
  let camera, frame, request = 0;

  async function enter(levelId = floor().id) {
    const attempt = ++request;
    const map = documentMap;
    if (!map) throw Error('请先选择地图。');
    const level = map.floors.find(item=>item.id===levelId);
    if (!level) throw Error('当前楼层没有可用的地图。');
    const revision = compileRevision;
    const result = await api('/api/maps/compile', clone(map));
    if (attempt !== request || map !== documentMap || revision !== compileRevision) return;
    if (!result.validation.valid) throw Error('地图校验未通过，请修正后再预览。');
    const compiled = result.floors.find(item=>item.id===level.id);
    const plan = wardSceneFloors(map).find(item=>map.floors[item.level-1]===level);
    if (!compiled || !plan) throw Error('当前楼层没有可用的地图。');
    const obstacles = compiled.rectangles.map(box=>({
      id:box.id,kind:'obstacle',wardKind:box.kind,
      x:box.x+level.width/2,y:level.height/2-box.y,angle:-(box.rotation||0),
      length:box.width,width:box.height,height:box.kind==='wall'?2.7:box.kind==='bed'?.65:.95
    }));
    const scene = {...plan,objects:[...obstacles,...plan.objects.filter(obj=>obj.kind==='parking')]};
    const pose = ZhongyiWalk.walkSpawn(scene,obstacles);
    if (!pose) throw Error('当前楼层没有可用的漫游起点。');
    camera?.renderer.dispose();
    cancelAnimationFrame(frame);
    camera=null;
    const renderer = ZhongyiWalk.createWalkRenderer(screen);
    try {
      renderer.load(scene,false);
      panel.hidden=false;
      viewport.dataset.walking='true';
    } catch (error) {
      renderer.dispose();
      throw error;
    }
    camera={renderer,scene,obstacles,pose,time:performance.now()};
    options('walkFloor',map.floors.map(item=>[item.id,item.name]),level.id);
    status.textContent=level.name+' · 人眼漫游';
    screen.focus();
    frame=requestAnimationFrame(update);
  }

  function update(time) {
    if (panel.hidden || !camera) return;
    const {pose,scene,obstacles,renderer}=camera;
    const elapsed=Math.min(.05,(time-camera.time)/1000);
    camera.time=time;
    const forward=Number(keys.has('w'))-Number(keys.has('s'));
    const side=Number(keys.has('d'))-Number(keys.has('a'));
    const pace=elapsed*1.8/(Math.hypot(forward,side)||1);
    const dx=(forward*Math.cos(pose.yaw)-side*Math.sin(pose.yaw))*pace;
    const dy=(forward*Math.sin(pose.yaw)+side*Math.cos(pose.yaw))*pace;
    ZhongyiWalk.moveWalker(scene,obstacles,pose,dx,dy);
    renderer.draw(pose);
    frame=requestAnimationFrame(update);
  }

  action('ward3dWalk',()=>enter());
  action('ward3dRestart',()=>enter(walkFloor.value));
  walkFloor.onchange=()=>enter(walkFloor.value).catch(error=>notice(error.message));
  function close(restoreFocus=true) {
    const wasOpen=!panel.hidden;
    ++request;
    cancelAnimationFrame(frame);
    keys.clear();
    camera?.renderer.dispose();
    camera=null;
    panel.hidden=true;
    delete viewport.dataset.walking;
    if (wasOpen && restoreFocus) $('ward3dWalk').focus();
  }
  window.closeWardWalk=close;
  $('ward3dClose').onclick=()=>close();
  screen.addEventListener('webglcontextlost',event=>{
    event.preventDefault();
    cancelAnimationFrame(frame);
    status.textContent='三维渲染连接已中断，请退出后重新打开。';
  });
  window.addEventListener('blur',()=>keys.clear());
  panel.addEventListener('keydown',event=>{
    if (event.key==='Escape') {event.preventDefault();event.stopPropagation();close();return;}
    if (event.target!==screen) return;
    const key=event.key.toLowerCase();
    if (!motion.has(key)) return;
    keys.add(key);
    event.preventDefault();
  });
  panel.addEventListener('keyup',event=>keys.delete(event.key.toLowerCase()));
  screen.addEventListener('pointerdown',event=>screen.setPointerCapture(event.pointerId));
  screen.addEventListener('pointermove',event=>{
    if (!camera || !screen.hasPointerCapture(event.pointerId)) return;
    camera.pose.yaw+=event.movementX*.004;
    camera.pose.pitch=Math.max(-.45,Math.min(.45,camera.pose.pitch-event.movementY*.004));
  });
})();
