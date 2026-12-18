'use strict';

const workspaceViews={
  overview:{title:'主工作台',section:'overview'},
  map:{title:'病区地图',section:'configuration'},
  fleet:{title:'机器人车队',section:'configuration'},
  tasks:{title:'巡检任务',section:'operations'},
  monitor:{title:'实时执行',section:'operations'},
  archive:{title:'归档管理',section:'records'},
  replay:{title:'历史回放',section:'records'}
};
const sectionDestinations={overview:'overview',operations:'tasks',configuration:'map',records:'replay'};
let workspaceView='overview',workspaceInitialized=false,workspaceSwitching=false,workspaceRunStamp='';
let workspaceRenderStamp='';
let workspaceReplaySeen=null;
let workspaceConnected=null;
const archiveSections = {
  issues: {panel:'closedIssues', refresh:()=>refreshIssues(true)},
  maps: {panel:'mapManager', refresh:()=>archivedMapManager.refresh()},
  tasks: {panel:'archivedTasks', refresh:()=>refreshArchivedTasks()}
};
let archiveCategory='maps', archivedTasks=[], archivedTasksLoading=false;
const workspaceGuideSteps=[
  ['map','准备地图','选择已有版本，或从模板、空白地图开始。设置楼层、床位、服务点、停车点和电梯后，保存新版本。'],
  ['fleet','配置车队','选择车型，为车辆分配独立停车点，保存机器人车队。先做车型通行预览，再准备巡查。'],
  ['tasks','创建巡检任务','创建任务，按床位、病房或楼层选择巡检范围。保存后到实时执行页启动巡查，队列会自动下发。'],
  ['monitor','查看执行过程','下发任务后自动分配车辆和路线。在这里查看执行进度、楼层覆盖、电梯状态及事件记录。']
];
function workspaceAllowsEditing() { return !workspaceInitialized||(workspaceView==='map'&&!$('mapBatchManager').open); }
function workspaceAllowsPerceptionView() { return !workspaceInitialized||['monitor','replay'].includes(workspaceView); }
function workspaceSetConnection(connected) {workspaceConnected=connected;renderWorkbench();}
function workspaceEventCsv(events) {
  const keys=[...new Set(events.flatMap(event=>Object.keys(event)))];
  if(!keys.length)keys.push('event_id','step','event');
  const quote=value=>'"'+String(value??'').replaceAll('"','""')+'"';
  const rows=[keys,...events.map(event=>keys.map(key=>typeof event[key]==='object'?JSON.stringify(event[key]):event[key]))];
  return '\ufeff'+rows.map(row=>row.map(quote).join(',')).join('\r\n');
}
function visitCounts(tasks) {
  const counts={waiting:0,active:0,blocked:0,completed:0};
  const keys=new Map([['pending','waiting'],['queued','waiting'],['assigned','active'],['blocked','blocked'],['completed','completed']]);
  for(const task of tasks) {
    const key=keys.get(task.status);
    if(key) counts[key]++;
  }
  return counts;
}
function workspaceFacts(map,config,snapshot,records=[],geometry=null) {
  const models=new Set(config.models.map(model=>model.id));
  const enabled=config.instances.filter(vehicle=>vehicle.enabled!==false);
  const occupied=new Set();
  const invalidIds=[];
  for(const vehicle of enabled) {
    const level=map.floors.find(item=>item.id===vehicle.floor_id);
    const key=vehicle.floor_id+':'+vehicle.parking_id;
    if(!models.has(vehicle.model_id)||!level?.objects.some(item=>item.kind==='parking'&&!item.charger&&item.id===vehicle.parking_id)||occupied.has(key)) invalidIds.push(vehicle.id);
    occupied.add(key);
  }
  const matches=!!map.version&&!!snapshot&&snapshot.map_id===map.id&&snapshot.map_version===map.version;
  const ended=matches&&!!snapshot.ended;
  const current=matches&&!ended;
  const visits=matches?snapshot.tasks||[]:[];
  return {saved:!!map.version,ended,floors:map.floors.length,vehicles:enabled.length,invalid:invalidIds.length,invalidIds,
    fleetReady:enabled.length>0&&!invalidIds.length,current,geometry,
    records:records.filter(record=>!record.archived).length,
    ...visitCounts(visits),
    total:visits.length,started:current&&!!snapshot.started,paused:current&&!!snapshot.paused};
}
function workspaceSuggestion(facts) {
  if(!facts.saved||facts.geometry===false)return 'map';
  if(!facts.fleetReady)return 'fleet';
  if(!facts.current||!facts.total)return 'tasks';
  return 'monitor';
}
function workspaceElement(tag,className,text) {
  const element=document.createElement(tag);if(className)element.className=className;
  if(text!==undefined)element.textContent=text;return element;
}
function workspaceScope(element,views) {
  element.dataset.workspace=views;return element;
}
function showArchiveCategory(category) {
  archiveCategory = category;
  for (const [name, section] of Object.entries(archiveSections)) $(section.panel).hidden = name!==category;
  for (const button of document.querySelectorAll('[data-archive-category]')) {
    button.setAttribute('aria-pressed',String(button.dataset.archiveCategory===category));
  }
  return archiveSections[category].refresh();
}

async function openArchivedTaskRun(runId) {
  if (!documentMap) throw Error('地图工作区仍在加载，请稍后重试。');
  await switchWorkspace('replay');
  if (workspaceView!=='replay') return;
  const runs = $('runs');
  if (![...runs.options].some(option=>option.value===runId)) await $('refreshRuns').onclick();
  if (workspaceView!=='replay') return;
  if (![...runs.options].some(option=>option.value===runId)) throw Error('这项任务关联的运行暂无可用回放。');
  runs.value = runId;
  await $('loadReplay').onclick();
}

function renderArchivedTasks() {
  const query = $('archivedTaskSearch').value.trim().toLowerCase();
  const matches = archivedTasks.filter(task=>[task.number, task.id, task.map_id, ...task.beds]
    .join(' ').toLowerCase().includes(query));
  const rows = matches.map(task=>{
    const row = document.createElement('tr');
    row.insertCell().append(workspaceElement('strong','',task.number),workspaceElement('div','muted',task.map_id));
    row.insertCell().textContent = task.beds.join('、') || '—';
    row.insertCell().textContent = formatTaskCreation(task.archived_at) || '—';
    const playback = row.insertCell();
    if (task.run_id) {
      const button = workspaceElement('button','','查看回放');
      button.type = 'button';
      button.onclick = ()=>openArchivedTaskRun(task.run_id).catch(error=>notice(error.message));
      playback.append(button);
    } else playback.textContent = '—';
    const remove = workspaceElement('button','delete-task','删除任务');
    remove.type = 'button';
    remove.setAttribute('aria-label','删除任务 '+task.number);
    remove.onclick = async()=>{
      remove.disabled = true;
      try {
        const result = await deleteSavedTask(task,true);
        if (result) await refreshArchivedTasks();
      } catch(error) {
        notice(error.message);
      } finally {
        remove.disabled = false;
      }
    };
    row.insertCell().append(remove);
    return row;
  });
  $('archivedTaskRows').replaceChildren(...rows);
  $('archivedTaskStatus').textContent = matches.length ? '共 '+matches.length+' 项已归档任务。' :
    query ? '没有匹配的归档任务。' : '暂无已归档任务。';
}

async function refreshArchivedTasks() {
  if (archivedTasksLoading) return;
  archivedTasksLoading = true;
  $('archivedTaskStatus').textContent = '正在读取已归档任务…';
  $('archivedTaskSearch').disabled = true;
  try {
    archivedTasks = await api('/api/archives/tasks');
    renderArchivedTasks();
  } catch (error) {
    $('archivedTaskStatus').textContent = '读取失败。'+error.message;
  } finally {
    archivedTasksLoading = false;
    $('archivedTaskSearch').disabled = false;
  }
}

// Preview cards use the source robot_fleet.js scene and the ward model catalogue.
let fleetPreviewKey='';
function renderFleetModelPreviews() {
  const container=$('fleetModelPreviews');
  const models=configuration.models;
  const key=JSON.stringify(models.map(model=>[model.id,model.name,model.width,model.length,model.appearance]));
  if (key===fleetPreviewKey) return;
  fleetPreviewKey=key;
  container.replaceChildren();
  for (const model of models) {
    const card=workspaceElement('button','fleet-model-preview');
    card.type='button';
    const screen=workspaceElement('canvas');
    screen.width=180;
    screen.height=156;
    screen.setAttribute('aria-hidden','true');
    card.append(workspaceElement('strong','',model.name||model.id),screen);
    card.onclick=async()=>{
      const create=$('newInstance');
      if (create.disabled) return;
      await create.onclick();
      const choice=$('instance-model_id');
      if (choice && Array.from(choice.options).some(option=>option.value===model.id)) {
        choice.value=model.id;
        choice.dispatchEvent(new Event('change',{bubbles:true}));
      }
    };
    container.append(card);
    drawWardModelPreview(screen,model);
  }
}

function arrangeWorkspace() {
  const mapOptions=workspaceScope(workspaceElement('details','map-options'),'map');
  const mapOptionsContent=workspaceElement('div','map-options-content');
  const mapFiles=workspaceElement('div','bar');
  mapFiles.append($('openMapManager'),$('renameMap'),$('exportMap'),$('importMap').closest('label'));
  $('templateMapControls').append($('blank'));
  mapOptionsContent.append($('templateMapControls'),mapFiles,$('mapNameForm'));
  mapOptions.append(workspaceElement('summary','','地图选项'),mapOptionsContent);
  $('mapDocumentBar').append(mapOptions);
  $('useMapTemplate').addEventListener('click',()=>{mapOptions.open=false;});
  document.addEventListener('pointerdown',event=>{
    if(mapOptions.open && !mapOptions.contains(event.target)) mapOptions.open=false;
  });
  mapOptions.addEventListener('keydown',event=>{
    if(event.key==='Escape') {mapOptions.open=false;mapOptions.querySelector('summary').focus();}
  });
  const widthRow=$('floorWidth').closest('.bar'),fineRow=$('tool').closest('.bar');
  $('mapAdvancedSlot').append(widthRow,fineRow);
  const structure=$('drawFloor').closest('.build-tools');
  $('mapDocumentBar').after($('floorArea'));
  structure.prepend($('selectObject'),$('boxSelect'));
  structure.append($('rotate'),$('deleteObject'),$('undo'));
  workspaceScope(structure,'map');
  $('mapDocumentBar').after(structure);
  const floorControls=workspaceElement('div','bar');
  floorControls.setAttribute('role','group');
  floorControls.setAttribute('aria-label','楼层操作');
  floorControls.append(...$('floorTools').children);
  $('floorTools').remove();
  $('modelingFloors').prepend(floorControls);
  const modelingTabs=Array.from($('mapModelingPanel').querySelectorAll('[role=tab]'));
  function selectModelingTab(tab) {
    for (const candidate of modelingTabs) {
      const selected=candidate===tab;
      candidate.setAttribute('aria-selected',String(selected));
      candidate.tabIndex=selected?0:-1;
      $(candidate.getAttribute('aria-controls')).hidden=!selected;
    }
  }
  modelingTabs.forEach((tab,index)=>{
    tab.onclick=()=>selectModelingTab(tab);
    tab.onkeydown=event=>{
      const offset=event.key==='ArrowRight'?1:event.key==='ArrowLeft'?-1:0;
      if (!offset) return;
      event.preventDefault();
      const next=modelingTabs[(index+offset+modelingTabs.length)%modelingTabs.length];
      selectModelingTab(next);
      next.focus();
    };
  });
  const catalog=$('catalog'),catalogHint=catalog.nextElementSibling;
  $('catalogSlot').append(catalog,catalogHint);
  const background=$('background').closest('fieldset');
  const backgroundDetails=workspaceElement('details');backgroundDetails.append(workspaceElement('summary','','底图建模与 IFC 导出'),background);
  $('mapAdvancedSlot').append(backgroundDetails);
  for(const id of ['templateMapControls','openMapManager','renameMap','blank','saveMap','exportMap','mapNameForm','addFloor','copyFloor','renameFloor','deleteFloor','floorNameForm','wallStatus'])
    workspaceScope($(id),'map');
  workspaceScope($('importMap').closest('label'),'map');
  for(const id of ['mapModelingPanel'])workspaceScope($(id),'map');
  for(const id of ['modelsPanel','fleetPanel'])workspaceScope($(id),'fleet');
  workspaceScope($('tasksPanel'),'tasks replay');
  workspaceScope($('manageBeds'),'tasks');workspaceScope($('newTask'),'tasks');workspaceScope($('taskEditor'),'tasks');
  workspaceScope($('replayPanel'),'replay');
  $('workspaceAside').prepend($('replayPanel'),$('wardDispatchCamera'));
  $('wardDispatchCamera').hidden=false;
  const runtimeActions=$('runtimeActions');$('mapDocumentBar').after(runtimeActions);
  runtimeActions.after(workspaceScope($('runtime'),'tasks monitor replay'));
  workspaceScope($('runtimePanel'),'monitor replay');$('runtimePanel').querySelector('h2').textContent='楼层覆盖与事件';
  workspaceScope($('runtimeActions'),'tasks monitor');
  const runControls=workspaceScope(workspaceElement('div','bar'),'monitor');
  runControls.id='activeRunControls';
  runControls.append($('pause'),$('resume'),$('endRun'),$('speed').closest('label'));
  const driveLabel=workspaceElement('label','','车速 ');
  driveLabel.title='只调节车队平移速度，倍速控制整个仿真时钟';
  const drive=document.createElement('select');
  drive.id='driveSpeed';
  for(const v of [.25,.5,1,1.5,2])drive.add(new Option(v+' m/s',String(v)));
  drive.value='2';
  drive.onchange=async()=>{
    try{
      await command({action:'set_drive_speed',run_id:state.run_id,speed:Number(drive.value)});
    }catch(error){
      drive.value=String(state.drive_speed??2);
      notice(error.message);
    }
  };
  driveLabel.append(drive);
  runControls.append(driveLabel);
  runtimeActions.append(runControls);
  runControls.append($('liveVisitors'));
  workspaceScope($('eventDetails'),'monitor replay');
  workspaceScope($('start'),'tasks monitor');
  // A single set of controls is moved, preserving all event handlers and drafts.
  const preparation=workspaceScope(workspaceElement('section'),'fleet');preparation.id='fleetPreparation';
  preparation.append(workspaceElement('h2','','通行检查与巡查准备'));
  const checks=workspaceElement('ul','readiness-list');checks.id='fleetReadiness';preparation.append(checks);
  const buttons=workspaceElement('div','bar');
  const prepare=workspaceElement('button','primary','准备当前地图');prepare.type='button';prepare.id='fleetPrepare';
  prepare.onclick=()=>prepareWorkspaceRun();buttons.append($('preview'),prepare);
  const demos=workspaceElement('div','bar');
  const astar=workspaceElement('button','','A* 寻路演示');
  astar.id='openAstarDemo';astar.type='button';
  astar.onclick=()=>$('astarDemo').showModal();
  const planner=workspaceElement('button','','D* Lite 动态避障演示');
  planner.type='button';planner.onclick=()=>window.open('/planner','_blank','noopener');
  demos.append(astar,planner);
  preparation.append(buttons,$('previewResult'),demos);$('workspaceAside').append(preparation);
  const tools=workspaceScope(workspaceElement('section'),'tasks monitor replay');
  const toolsDetails=workspaceElement('details','operation-tools');
  toolsDetails.append(workspaceElement('summary','','运行设置与诊断'));
  const policy=workspaceScope(workspaceElement('details'),'tasks monitor');
  policy.append(workspaceElement('summary','','调度与避障策略'),$('dispatchPolicyPanel'));
  const diagnostics=workspaceScope(workspaceElement('div','workspace-diagnostics'),'monitor replay');
  diagnostics.id='workspaceDiagnostics';
  const statusDetails=workspaceElement('details');
  statusDetails.append(workspaceElement('summary','','电梯与通道状态'));
  for(const [panelId,controlsId] of [['elevatorMonitor','elevatorControls'],['passageMonitor','passageControls']]) {
    const panel=$(panelId),controls=$(controlsId),debug=workspaceElement('details');
    workspaceScope(debug,'monitor');debug.append(workspaceElement('summary','','仿真测试工具'),controls);panel.append(debug);statusDetails.append(panel);
  }
  const perceptionDetails=workspaceElement('details');
  perceptionDetails.append(workspaceElement('summary','','测距与障碍测试'),$('perceptionMonitor'));
  diagnostics.append(statusDetails,perceptionDetails);
  tools.id='workspaceTools';
  toolsDetails.append(diagnostics,policy);
  tools.append(toolsDetails);
  $('workspaceAside').append(tools);
  const robots=workspaceScope(workspaceElement('section'),'monitor');robots.id='workspaceRobots';
  robots.append(workspaceElement('h2','','车辆状态'),workspaceElement('div'));robots.lastChild.id='workspaceRobotRows';
  $('workspaceAside').prepend(robots,$('wardDispatchCamera'));
  const overview=workspaceScope(workspaceElement('div','run-overview'),'tasks monitor replay');overview.id='workspaceRunOverview';
  for(const [id,label] of [['wbWaiting','等待分配的床位'],['wbActive','正在执行的床位'],['wbBlocked','受阻的床位'],['wbCompleted','已完成的床位']]) {
    const cell=workspaceElement('div');cell.append(workspaceElement('span','',label));const count=workspaceElement('strong','','0');count.id=id;cell.append(count);overview.append(cell);
  }
  $('canvasColumn').prepend(overview);
  const replayEmpty=workspaceScope(workspaceElement('section','replay-empty'),'replay');replayEmpty.id='replayEmpty';
  replayEmpty.append(workspaceElement('span','empty-illustration','↶'),workspaceElement('h2','','选择一次巡查，回看执行过程'),workspaceElement('p','muted','在右侧选择历史运行并加载，可查看对应地图、床位任务和车辆轨迹。'));
  $('canvasColumn').prepend(replayEmpty);
  const hint=workspaceElement('p');hint.id='canvasModeHint';$('mapCanvasPanel').append(hint);
  $('eventDetails').querySelector('a').onclick=event=>{
    if(!replay)return;
    event.preventDefault();
    const url=URL.createObjectURL(new Blob([workspaceEventCsv(replay.events||[])],{type:'text/csv;charset=utf-8'}));
    const download=document.createElement('a');download.href=url;download.download='replay-events.csv';document.body.append(download);download.click();download.remove();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
  for(const [index,[view,title,text]] of workspaceGuideSteps.entries()) {
    const row=workspaceElement('li');row.append(workspaceElement('span','guide-index',String(index+1)));
    const content=workspaceElement('div');content.append(workspaceElement('strong','',title),workspaceElement('p','',text));
    const link=workspaceElement('button','','前往'+workspaceViews[view].title+' →');link.type='button';
    link.onclick=()=>{$('workbenchGuide').close();switchWorkspace(view);};content.append(link);row.append(content);$('guideSteps').append(row);
  }
}
function applyWorkspaceScopes() {
  for(const element of document.querySelectorAll('[data-workspace]'))
    element.classList.toggle('workspace-hidden',!element.dataset.workspace.split(' ').includes(workspaceView));
}
async function switchWorkspace(view,{hash=true,focus=true}={}) {
  if(!workspaceViews[view]||workspaceSwitching)return;
  if(dragging||buildingGesture||catalogDrag||cameraDrag){notice('请先完成当前拖动，再切换分区。');return;}
  workspaceSwitching=true;
  try {
    if(view!=='map') {
      if ($('mapBatchManager').open) $('mapBatchManager').close();
      document.querySelector('.map-options').open=false;
    }
    if(view!=='fleet'&&$('instanceEditor').open)closeVehicleEditor();
    if(view!=='replay')cancelReplayLoad();
    if(replay&&view!=='replay')await $('exitReplay').onclick();
    if(taskPicking&&view!=='tasks')setTaskPicking(false);
    if(view!=='tasks'&&$('taskFloorPicker').open)$('taskFloorPicker').close();
    pickingObstaclePosition=false;$('pickObstaclePosition').setAttribute('aria-pressed','false');
    calibration=null;groupSelection.clear();hideModelTooltip();setBuildMode('select');
    window.closeWardWalk?.(false);
    workspaceView=view;document.body.dataset.workspaceView=view;
    const mapBar=$('mapDocumentBar');
    if (view==='map') $('modelingDocumentControls').append(mapBar);
    else $('mapCanvasPanel').prepend(mapBar);
    if (documentMap&&['overview','map','monitor'].includes(view)) setBuildingOverview(true);
    if (hash&&location.hash!=='#'+view) window.history.pushState(null,'','#'+view);
    for (const button of document.querySelectorAll('[data-view]')) {
      if (button.dataset.view===view) button.setAttribute('aria-current','page');
      else button.removeAttribute('aria-current');
    }
    const info=workspaceViews[view];
    for (const button of document.querySelectorAll('[data-section]')) {
      if (button.dataset.section===info.section) button.setAttribute('aria-current','page');
      else button.removeAttribute('aria-current');
    }
    document.querySelector('.workspace-subnav').hidden=view==='overview';
    $('workspaceTitle').textContent=info.title;
    document.title=info.title+' · 病区巡查工作台';
    applyWorkspaceScopes();workspaceRenderStamp='';renderWorkbench();
    if(['tasks','monitor'].includes(view) && documentMap) refreshIssues();
    if(view==='archive') showArchiveCategory(archiveCategory);
    if(view==='fleet'){setFleetQueueOpen(true);renderFleetQueue();}
    if(view==='replay'&&!$('runs').options.length)await $('refreshRuns').onclick();
    if(view==='tasks'&&$('taskEditor').hidden) {showTaskPanel('savedTaskQueue',true);if(documentMap&&configuration)renderTaskQueues(viewingCurrentRun());}
    if(view==='replay'&&replay){showTaskPanel('savedTaskQueue',true);renderTaskQueues(true);}
    updateViewportHelp();
    if(documentMap&&configuration)draw();
    if(focus){
      const title=$(view==='map'?'modelingTitle':'workspaceTitle');
      title.focus({preventScroll:true});
      window.scrollTo({top:0});
    }
  } catch(error){notice(error.message);}
  finally{workspaceSwitching=false;}
}
function prepareWorkspaceRun() {
  if(replay)return;
  return Promise.resolve($('start').onclick()).then(()=>renderWorkbench()).catch(error=>notice(error.message));
}
function renderWorkbench() {
  if(!workspaceInitialized||!documentMap||!configuration)return;
  const facts=workspaceFacts(documentMap,configuration,state,taskRecords,checkedGeometry?.map===documentMap?checkedGeometry.valid:null);
  window.renderWardDispatchCamera?.();
  if (workspaceView==='fleet') renderFleetModelPreviews();
  const available=isAvailableMapVersion(documentMap);
  const inReplay=!!replay;
  $('eventDetails').querySelector('a').textContent=inReplay?'下载本次回放全部事件 CSV':'下载当前运行事件 CSV';
  if(inReplay&&workspaceReplaySeen!==replay) {
    workspaceReplaySeen=replay;showTaskPanel('savedTaskQueue',true);renderTaskQueues(true);
  }
  for(const id of ['mapCanvasPanel','tasksPanel','runtimePanel','workspaceRunOverview','workspaceTools'])
    $(id).classList.toggle('replay-awaiting',workspaceView==='replay'&&!inReplay);
  $('replayEmpty').classList.toggle('replay-awaiting',inReplay);
  $('replaySlider').disabled=!inReplay||!replay.snapshots.length;$('exitReplay').disabled=!inReplay;
  $('loadReplay').disabled=replayLoading||!$('runs').options.length;
  $('loadReplay').textContent=replayLoading?'正在加载…':'加载回放';
  const connected=workspaceConnected!==false&&!!state?.robots&&!state?.error;
  $('workspaceConnectionDot').dataset.connected=String(connected);
  const connection=state?.error?'服务异常':connected?'本地服务已连接':workspaceConnected===false?'连接中断，正在重连':'正在连接服务';
  if($('workspaceConnection').textContent!==connection)$('workspaceConnection').textContent=connection;
  renderMqtt((inReplay?replayDraft?.liveState:state)?.mqtt_status,connected);
  const tasks=inReplay?state?.tasks||[]:facts.current?state.tasks||[]:[];
  const {waiting,active,blocked,completed}=visitCounts(tasks);
  const counts=[waiting,active,blocked,completed];
  $('wbBlocked').classList.toggle('has-blocks',blocked>0);
  for(const [i,id] of ['wbWaiting','wbActive','wbBlocked','wbCompleted'].entries())if($(id).textContent!==String(counts[i]))$(id).textContent=String(counts[i]);
  const changingRun=!!pendingRun||!!pendingEndRun;
  $('activeRunControls').hidden=!facts.current || (editedFleetRunId && editedFleetRunId===state?.run_id);
  const noticeText=$('notice').textContent;
  $('notice').classList.toggle('workspace-hidden',noticeText===$('runtime').textContent);
  if (['tasks','monitor'].includes(workspaceView) && !facts.current && !facts.ended && !changingRun) {
    $('runtime').textContent=!available?'请先保存病区地图。':
      !facts.fleetReady?'请先在「配置」中设置机器人和停车点。':'准备巡查后即可启动。';
  }
  $('fleetPrepare').disabled=!!replay||!available||!facts.fleetReady||changingRun;
  $('start').disabled=!!replay||!available||!facts.fleetReady||changingRun;
  $('start').hidden=facts.current&&editedFleetRunId!==state?.run_id;
  const stamp=JSON.stringify([facts.saved,facts.fleetReady,facts.invalid,facts.geometry,workspaceView,inReplay]);
  if(stamp!==workspaceRenderStamp) {
    $('fleetReadiness').replaceChildren();
    for(const [complete,label] of [[facts.saved,'地图已保存为版本'],[facts.fleetReady,facts.invalid?facts.invalid+' 台车辆的车型或停车点需要调整':'已配置车辆和独立停车点'],[facts.geometry===true,'地图几何检查通过']]) {
      const item=workspaceElement('li','',(complete?'✓ ':'○ ')+label);item.dataset.complete=String(complete);$('fleetReadiness').append(item);
    }
    $('canvasModeHint').textContent=workspaceView==='map'?'编辑模式 · 使用画布上方工具绘图，右侧管理物件、楼层和电梯。':workspaceView==='tasks'?'任务模式 · 点击「创建任务」后，可按床位、病房或楼层选择巡检范围。':workspaceView==='fleet'?'车队模式 · 地图仅供查看，车辆位置由所属楼层和停车点决定。':inReplay?'历史回放 · 地图与车辆为该次运行的记录。':'运行模式 · 浏览路线和车辆状态，编辑布局请切换「病区地图」。';
    workspaceRenderStamp=stamp;
  }
  const robots=(facts.current||inReplay)?state?.robots||[]:[];
  const chargers=(facts.current||inReplay)?state?.chargers||[]:[];
  const robotStamp=JSON.stringify([chargers,documentMap.floors.map(level=>[level.id,level.name]),robots.map(robot=>[robot.id,robot.floor_id,robot.status,robot.battery_percent,robot.returning_to_parking,robot.replan,robot.charge_wait,robot.charger])]);
  if(robotStamp!==workspaceRunStamp) {
    const rows=$('workspaceRobotRows');rows.replaceChildren();
    const statuses={idle:'空闲',moving:'行驶中',servicing:'服务中',waiting:'等待',blocked:'受阻',assigned:'执行中',completed:'已完成',
      returning:'返回停车点',waiting_parking:'等待停车点',parked:'已停车',charging:'充电中',to_charger:'前往充电桩',waiting_charge:'等待充电',
      waiting_elevator:'候梯',riding_elevator:'乘梯',waiting_elevator_exit:'等待出梯',exiting_elevator:'驶离电梯'};
    for(const robot of robots) {
      const row=workspaceElement('div','robot-state'),left=workspaceElement('div','',robot.id);
      left.append(workspaceElement('small','',documentMap.floors.find(level=>level.id===robot.floor_id)?.name||'跨层运行'));
      const home=chargers.find(c=>c.id===robot.parking_id);
      if(home)left.append(workspaceElement('small','','返停 ≤ '+robot.parking_charge_percent+'% 充至 100%'));
      if(robot.charger) {
        const dock=robot.charger;
        const level=documentMap.floors.find(f=>f.id===dock.floor_id)?.name || dock.point?.[0]+'F';
        const target=dock.target==null?'等待空桩':'目标 '+dock.target+'%';
        left.append(workspaceElement('small','',level+' · '+dock.number+' · '+target));
        if(robot.status==='charging'){
          const progress=document.createElement('progress');
          progress.max=100;
          progress.value=robot.battery_percent;
          progress.setAttribute('aria-label',robot.id+' 充电进度');
          left.append(progress);
        }
      }
      if(robot.charge_wait) left.append(workspaceElement('small','',robot.charge_wait));
      if(robot.decision) left.append(workspaceElement('small','',robot.decision.label));
      if(robot.status==='blocked') {
        const visit=tasks.find(task=>task.robot_id===robot.id&&task.status==='blocked');
        if(visit?.reason) left.append(workspaceElement('small','',visit.reason));
      }
      const plan=robot.replan;
      if(plan) left.append(workspaceElement('small','',
        '重规划 '+plan.count+' 次 · '+plan.algorithm+(plan.reused?' 增量修复':'')+
        (plan.expanded==null?'':' · 扩展 '+plan.expanded+' 个节点')));
      const status=statuses[robot.status]||robot.status||'—';
      const activity=robot.returning_to_parking&&robot.status!=='returning'?'返停 · '+status:status;
      row.append(left,workspaceElement('span','',activity+' · '+(robot.battery_percent==null?'—':Number(robot.battery_percent.toFixed(1)))+'%'));rows.append(row);
    }
    if(!robots.length)rows.append(workspaceElement('p','muted','准备当前地图的巡查后，在这里查看车辆状态。'));
    if(chargers.length) rows.append(workspaceElement('h3','','停车充电与共享桩'));
    for(const dock of chargers) {
      const level=documentMap.floors.find(f=>f.id===dock.floor_id);
      const line=workspaceElement('div','robot-state');
      const label=workspaceElement('div','',(level?.name||dock.floor_id)+' · '+dock.number);
      const owner=robots.find(r=>r.parking_id===dock.id);
      label.append(workspaceElement('small','',(owner?owner.id+' 固定车位':dock.parking?'充电车位':'共享桩')+' · '+dock.rate+' 百分点 / 仿真分钟'));
      line.append(label,workspaceElement('span','',dock.robot_id?
        dock.robot_id+((dock.phase||dock.status)==='charging'?' · 充电中':' · 已预约'):owner?.status==='parked'?'已停靠':'空闲'));
      rows.append(line);
    }
    workspaceRunStamp=robotStamp;
  }
}
let mqttStamp='';
function renderMqtt(info,connected) {
  const button=$('mqttButton');
  button.hidden=!info;
  if(!info)return;
  const online=connected&&info.connected;
  const caption=!connected?'MQTT 状态未知':!online?'MQTT 重连中':info.pending?'MQTT 待回执 '+info.pending:'MQTT 已连接';
  if(button.textContent!==caption)button.textContent=caption;
  button.dataset.online=String(online);
  if(!$('mqttDialog').open)return;
  const stamp=JSON.stringify([info,connected]);
  if(stamp===mqttStamp)return;
  mqttStamp=stamp;
  $('mqttEndpoint').textContent='本机代理 · 127.0.0.1:'+info.port+' · '+caption;
  const row=(label,value)=>{
    const line=workspaceElement('div','mqtt-line');
    line.append(workspaceElement('span','',label),workspaceElement('span','',value));
    return line;
  };
  $('mqttClients').replaceChildren(...[['工作台','console'],['车队接收端','fleet'],['模拟采样服务','sampler']]
    .map(([name,key])=>row(name,!connected?'未知':info[key]?'在线':'正在重连')));
  const devices=Object.entries(info.robots);
  $('mqttDevices').replaceChildren(...devices.map(([id,live])=>row(id,!connected?'未知':live?'在线':'离线')));
  if(!devices.length)$('mqttDevices').textContent='准备巡查后显示车辆心跳。';
  $('mqttCount').textContent='已接收 '+info.received+' 条 · 等待回执 '+info.pending+' 条';
  $('mqttLog').replaceChildren(...info.recent.map(msg=>row(msg.topic,msg.at+' · QoS '+msg.qos)));
}
function initializeWorkspace() {
  $('mqttButton').onclick=()=>{$('mqttDialog').showModal();mqttStamp='';renderWorkbench();};
  $('mqttClose').onclick=()=>$('mqttDialog').close();
  arrangeWorkspace();workspaceInitialized=true;
  const previousRender=renderState;renderState=function(){previousRender();renderWorkbench();};
  const previousConfig=configOptions;configOptions=function(...args){previousConfig(...args);renderWorkbench();};
  const previousDirty=dirty;dirty=function(){previousDirty();renderWorkbench();};
  for(const button of document.querySelectorAll('[data-section]'))button.onclick=()=>{
    if (workspaceViews[workspaceView].section!==button.dataset.section) switchWorkspace(sectionDestinations[button.dataset.section]);
  };
  for(const button of document.querySelectorAll('[data-view]'))button.onclick=()=>switchWorkspace(button.dataset.view);
  for(const button of document.querySelectorAll('[data-archive-category]'))button.onclick=()=>showArchiveCategory(button.dataset.archiveCategory);
  $('archivedTaskSearch').oninput=renderArchivedTasks;
  $('openMapManager').onclick=()=>{
    $('openMapManager').focus();
    $('mapBatchManager').showModal();
    return savedMapManager.refresh({resetSearch:true});
  };
  $('closeMapManager').onclick=()=>$('mapBatchManager').close();
  const showGuide=()=>{$('workbenchGuide').showModal();};
  $('openGuide').onclick=showGuide;
  $('closeGuide').onclick=()=>$('workbenchGuide').close();
  $('guideContinue').onclick=()=>{
    $('workbenchGuide').close();if(documentMap&&configuration)switchWorkspace(workspaceSuggestion(workspaceFacts(documentMap,configuration,state,taskRecords,checkedGeometry?.valid)));
  };
  action('saveConfig',async()=>{await api('/api/editor/config',configuration);notice('机器人车队已保存，可以进行通行预览并准备巡查。');renderWorkbench();});
  action('refreshRuns',async()=>{
    const chosen=$('runs').value,all=await api('/api/runs/summary');
    const entries=all.filter(record=>record.has_snapshots||$('replayIncludeEmpty').checked);
    options('runs',entries.map(record=>[record.id,record.name+' v'+record.version+' · '+new Date(record.created_at*1000).toLocaleString('zh-CN',{hour12:false})+(record.has_snapshots?'':' · 未开始')]),chosen);
    if(!$('runs').value&&entries.length)$('runs').selectedIndex=0;
    $('replayRecordsStatus').textContent=entries.length?'共 '+entries.length+' 条记录，选择后加载。':'暂无可回放的运行。巡查开始并生成记录后，会显示在这里。';
    renderWorkbench();
  });
  $('replayIncludeEmpty').onchange=()=>$('refreshRuns').click();
  window.addEventListener('hashchange',()=>switchWorkspace(location.hash.slice(1)||'overview',{hash:false}));
  const requested=location.hash.slice(1)||'overview';
  switchWorkspace(workspaceViews[requested]?requested:'overview',{hash:false,focus:false});
}
initializeWorkspace();
