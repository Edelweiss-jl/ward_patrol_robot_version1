'use strict';
const $ = id => document.getElementById(id);
const canvas = $('canvas'), ctx = canvas.getContext('2d');
let documentMap, configuration, versions = [], selected = null, history = [], compiled = [], preview = [], state = null;
let dragging = null, calibration = null, replay = null, backgroundImage = null, backgroundUrl = null;
let runningMap = null, pendingRun = null, pendingEndRun = null;
let replayRequest = 0, replayLoading = false, replayDraft = null;
const vehicleColors = {red:['红色','#da4651'],yellow:['黄色','#ecb629'],blue:['蓝色','#3279cf'],
  green:['绿色','#36a269'],purple:['紫色','#894fbc']};
let vehicleDraft = null, editedFleetRunId = null;
let modelDraft = null, modelDraftCollapsed = false, modelChangePending = false;
let taskPicking = false, taskMapId = null, taskRequestId = null, taskSubmitting = false;
let taskRecords = [], taskQueueRequest = 0, taskQueueTimer;
const selectedSavedTasks = new Set();
const taskBeds = new Set();
let workbenchBeds = new Map(), workbenchBedsMap = '', workbenchBedsRequest = null;
let pickingObstaclePosition = false, pendingSceneCommand = null;
const labels = {wall:'墙',door:'门',bed:'床',furniture:'家具',parking:'停车点',service:'服务点',elevator:'电梯入口',waiting:'候梯点',exit:'出梯区域',forbidden:'禁行区',one_way:'单向区域',single_lane:'单车窄通道'};
const clone = value => JSON.parse(JSON.stringify(value));
const uid = () => crypto.randomUUID().replaceAll('-','');
const list = value => value.split(',').map(v=>v.trim()).filter(Boolean);
const floor = () => documentMap.floors.find(f=>f.id===$('floor').value) || documentMap.floors[0];
const notice = value => {
  const message=$('notice');
  message.textContent=typeof value==='string'?value:JSON.stringify(value,null,2);
  message.classList.toggle('workspace-hidden',message.textContent===$('runtime').textContent);
};
async function api(path, data, readOptions) {
  const response = await fetch(path, data===undefined?readOptions:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
  const result = await response.json();
  if (!response.ok) {
    const error=Error(result.error || JSON.stringify(result));
    error.status=response.status;
    if (Array.isArray(result.conflicts)) error.conflicts=result.conflicts;
    throw error;
  }
  return result;
}
function action(id, callback, showError=notice) {$(id).onclick=()=>Promise.resolve().then(callback).catch(e=>showError(e.message));}
function options(id, values, chosen) {
  const element=$(id); element.replaceChildren();
  for (const [value,text] of values) {const option=new Option(text,value);element.add(option);}
  if (chosen!==undefined) element.value=chosen;
}
function checkpoint() {
  history.push({map:clone(documentMap),config:clone(configuration),floorId:floor().id});
  if (history.length>80) history.shift();
}
let checkedGeometry = null;
let compileRevision = 0;
function dirty() {rememberLiftPlacements(true);checkedGeometry=null;compileRevision++;documentMap.version=0;delete documentMap.digest;preview=[];syncMapOption();}
async function compile() {
  const revision=++compileRevision;
  const map=documentMap;
  const result=await api('/api/maps/compile',map);
  if (revision!==compileRevision || map!==documentMap) return;
  compiled=result.floors;
  checkedGeometry={...result.validation,map};
  if (!checkedGeometry.valid) notice([...checkedGeometry.structure,...checkedGeometry.geometry].join('\n'));
  draw();
  return checkedGeometry;
}
function refresh(previous=$('floor').value) {
  ensureElevatorCatalog();
  syncMapOption();
  if (!replay && documentMap.version) localStorage.setItem('ward-editor-map-version',mapVersionKey(documentMap));
  options('floor',documentMap.floors.map(f=>[f.id,f.name]),documentMap.floors.some(f=>f.id===previous)?previous:documentMap.floors[0].id);
  updatePlanStatus();
  hideBedTooltip();
  void refreshWorkbenchBeds();
  renderFloorTabs();
  renderModelQueue();
  renderFleetQueue();
  $('floorWidth').value=floor().width;$('floorHeight').value=floor().height;
  if (taskMapId!==documentMap.id || replay) {
    taskBeds.clear();
    taskRequestId=null;
    $('taskNotes').value='';
    $('taskBedNumber').value='';
    showTaskPanel('taskEditor',false);
    if (taskPicking) setTaskPicking(false);
    taskMapId=replay?null:documentMap.id;
    taskRecords=[];
    selectedSavedTasks.clear();
    clearTimeout(taskQueueTimer);
    taskQueueTimer=undefined;
    if (!replay) loadTaskRecords().catch(error=>taskFeedback(error.message));
  }
  $('newTask').disabled=!!replay;
  if (replay) showTaskPanel('taskEditor',false);
  if (!$('taskEditor').hidden) refreshTaskSuggestions();
  refreshTaskBeds();
  const parkingChoice=$('instance-parking_id');
  const vehicleFloor=documentMap.floors.find(level=>level.id===$('instance-floor_id')?.value);
  if (parkingChoice && vehicleFloor) {
    const numbers=parkingNumbers(vehicleFloor);
    for (const option of parkingChoice.options) {
      if (numbers.has(option.value)) option.text=numbers.get(option.value);
    }
  }
  inspector();renderState();renderElevatorManager();
}
function transform() {const f=floor(), scale=Math.min((canvas.width-48)/f.width,(canvas.height-80)/f.height);return {scale,x:canvas.width/2,y:canvas.height/2+10};}
function point(x,y) {const t=transform();return [t.x+x*t.scale,t.y-y*t.scale];}
function world(event) {const b=canvas.getBoundingClientRect(),t=transform();return [((event.clientX-b.left)*canvas.width/b.width-t.x)/t.scale, (t.y-(event.clientY-b.top)*canvas.height/b.height)/t.scale];}
function snap(value) {const step=Math.max(.01,Number($('snap').value)||.1);return Math.round(value/step)*step;}
function rectangle(o,color,outline=false) {
  const [x,y]=point(o.x,o.y),t=transform();ctx.save();ctx.translate(x,y);ctx.rotate(-(o.rotation||0)*Math.PI/180);
  ctx.fillStyle=color;ctx.strokeStyle=color;ctx.lineWidth=2;
  if(outline)ctx.strokeRect(-o.width*t.scale/2,-o.height*t.scale/2,o.width*t.scale,o.height*t.scale);
  else ctx.fillRect(-o.width*t.scale/2,-o.height*t.scale/2,o.width*t.scale,o.height*t.scale);
  ctx.restore();
}
let draw;
function field(parent,label,key,value,type='text') {const line=document.createElement('label');line.append(document.createTextNode(label));const input=document.createElement('input');input.id=key;input.type=type;input.value=value??'';line.append(input);parent.append(line);return input;}
function inspectorInfo(parent,label,value) {
  const row = document.createElement('div');
  row.className = 'inspector-info';
  const name = document.createElement('span');
  name.textContent = label;
  const content = document.createElement('strong');
  content.textContent = value;
  row.append(name,content);
  parent.append(row);
}
function inspectorChoice(parent,label,choices,current) {
  const row = document.createElement('label');
  row.append(document.createTextNode(label));
  const select = document.createElement('select');
  for (const [value,text] of choices) select.add(new Option(text,value));
  select.value = current ?? '';
  row.append(select);
  parent.append(row);
  return select;
}
function inspectorName(parent,label,id,object) {
  const input = field(parent,label,id,object.name||labels[object.kind]);
  input.required = true;
  return input;
}
function roomNumberError(level,value,exceptId) {
  if (value.length>24) return '病房编号最多 24 个字符。';
  if (value && level.objects.some(object=>object.kind==='door' && object.id!==exceptId &&
      object.room_number?.trim().toLowerCase()===value.toLowerCase())) {
    return '本楼层已有编号「'+value+'」的病房门洞。';
  }
  return '';
}
function bedDisplayName(bed,level) {
  const service = level.objects.find(object=>object.kind==='service' && object.bed_id===bed.id);
  return service ? service.name||'床旁服务点' : bed.name||'病床';
}
function openBedManagement() {
  window.open($('overviewBeds').href,'_blank','noopener');
}
$('manageBeds').onclick=openBedManagement;

function clearCopiedPatient(object) {
  if (object.kind!=='bed') return;
  delete object.patient;
  if (object.bed_status==='occupied') object.bed_status='';
}
function addBedProperties(form,level,bed,services) {
  const room = field(form,'所属病房','obj-room',bed.room_name);
  room.placeholder = '如 203';
  const suggested = level.objects.filter(object=>object.kind==='door' && object.room_number);
  if (suggested.length) {
    const list = document.createElement('datalist');
    list.id = 'ward-room-numbers';
    for (const door of suggested) {
      const option = document.createElement('option');
      option.value = door.room_number;
      list.append(option);
    }
    room.setAttribute('list',list.id);
    form.append(list);
  }
  inspectorInfo(form,'入住资料','保存地图后，在巡查任务 → 床位管理中维护');
  if (!services.length) inspectorInfo(form,'床旁服务点','未关联');
  const names = services.map((service,index)=>inspectorName(form,
    services.length===1?'床旁服务点名称':'床旁服务点 '+(index+1)+' 名称','obj-service-'+index,service));
  return () => {
    if (services.length) delete bed.name;
    bed.room_name = room.value.trim();
    services.forEach((service,index)=>{service.name=names[index].value.trim();});
  };
}
function addGeometryFields(form,object) {
  const fields = object.kind==='door' ? {width:'门宽（米）',door_height:'门净高（米）'}
    : object.kind==='elevator' && object.wall_id ? {width:'入口宽度（米）'}
    : {x:'X（米）',y:'Y（米）',width:'宽（米）',height:'深（米）',rotation:'旋转角度'};
  const inputs = Object.entries(fields).map(([key,label])=>{
      const input = field(form,label,'obj-'+key,object[key] ?? (key==='door_height'?2.1:key==='rotation'?0:null),'number');
      input.step = 'any';
      input.required = true;
      if (key==='width' || key==='height' || key==='door_height') input.min = '0.01';
      return [key,input];
    });
  return () => Object.fromEntries(inputs.map(([key,input])=>[key,Number(input.value)]));
}
function parkingNumbers(level) {
  const points=level.objects.filter(item=>item.kind==='parking');
  const numbers=new Map(points.filter(item=>item.parking_number).map(item=>[item.id,item.parking_number.trim()]));
  const used=new Set([...numbers.values()].map(number=>number.toLowerCase()));
  let sequence=1;
  for (const point of points) {
    if (numbers.has(point.id)) continue;
    while (used.has('p'+sequence)) sequence++;
    numbers.set(point.id,'P'+sequence);
    used.add('p'+sequence);
  }
  return numbers;
}
function addChargerProperties(form,level,point,parkingNumber,prefix='obj') {
  const enabled=field(form,'允许充电',prefix+'-charger','','checkbox');
  enabled.checked=!!point.charger || point.parking_charge!==false;
  const settings=document.createElement('div');
  form.append(settings);
  const shared=field(settings,'改为专用共享桩（不固定停车）',prefix+'-shared','','checkbox');
  shared.checked=!!point.charger;
  shared.disabled=configuration.instances.some(v=>v.floor_id===level.id && v.parking_id===point.id);
  const number=field(settings,'充电桩编号',prefix+'-charger-number',point.charger?.number || '');
  number.maxLength=24;
  number.placeholder='默认沿用停车点编号';
  const rate=numericSetting(settings,'充电速率（百分点/仿真分钟）',prefix+'-charger-rate',point.charger?.rate ?? point.parking_rate ?? 20,0.01,100);
  const synchronize=()=>{
    settings.hidden=!enabled.checked;
    number.closest('label').hidden=!shared.checked;
    number.disabled=!enabled.checked||!shared.checked;
    rate.disabled=!enabled.checked;
  };
  enabled.onchange=shared.onchange=synchronize;
  synchronize();
  return ()=>{
    if (!enabled.checked) return {parking_charge:false};
    if (shared.checked && configuration.instances.some(vehicle=>vehicle.floor_id===level.id && vehicle.parking_id===point.id)) {
      throw Error('请先解除车辆对此停车点的固定分配');
    }
    if (!Number.isFinite(rate.valueAsNumber) || rate.valueAsNumber<=0 || rate.valueAsNumber>100) {
      throw Error('充电速率须大于 0 且不超过 100');
    }
    return shared.checked?{charger:{number:number.value.trim() || parkingNumber(),rate:rate.valueAsNumber}}:
      {parking_charge:true,parking_rate:rate.valueAsNumber};
  };
}

function applyPowerSettings(point,power) {
  delete point.charger;
  delete point.parking_rate;
  delete point.parking_charge;
  Object.assign(point,power,{asset:power.charger?'charger':'parking'});
}

$('openChargerSettings').onclick=()=>{
  if (!documentMap || replay) return;
  const map=documentMap, level=floor(), dialog=$('chargerSettings'), form=$('chargerSettingsForm');
  const choice=$('chargerParkingPoint'), fields=$('chargerSettingsFields');
  const status=$('chargerSettingsStatus'), submit=$('applyChargerSettings');
  const points=level.objects.filter(point=>point.kind==='parking');
  const numbers=parkingNumbers(level);
  const fixed=new Set(configuration.instances.filter(vehicle=>vehicle.floor_id===level.id).map(vehicle=>vehicle.parking_id));
  $('chargerSettingsTitle').textContent=level.name+' · 充电桩设置';
  choice.replaceChildren();
  for (const point of points) {
    const label=numbers.get(point.id)+(point.charger?' · '+point.charger.number+'（充电桩）'
      : (fixed.has(point.id)?' · 固定车位':'')+(point.parking_charge===false?' · 不充电':' · 可充电'));
    const option=new Option(label,point.id);
    choice.add(option);
  }
  const initial=[...choice.options].find(option=>!option.disabled && option.value===selected);
  choice.value=initial?.value || [...choice.options].find(option=>!option.disabled)?.value || '';
  choice.disabled=!choice.value;
  let readCharger=null, dockX, dockY;
  const update=()=>{
    fields.replaceChildren();
    const point=points.find(item=>item.id===choice.value);
    submit.disabled=!point;
    if(point) {
      dockX=numericSetting(fields,'位置 X（米）','dockX',point.x,-level.width/2,level.width/2);
      dockY=numericSetting(fields,'位置 Y（米）','dockY',point.y,-level.height/2,level.height/2);
      dockX.required=dockY.required=true;
    }
    readCharger=point?addChargerProperties(fields,level,point,()=>numbers.get(point.id),'dialog'):null;
    status.textContent=point?(fixed.has(point.id)?'已分配车位可直接充电。如需改为专用共享桩，请先解除分配。':'')
      :'本层还没有停车点。请先从物品栏拖入停车点。';
  };
  choice.onchange=update;
  const apply=async event=>{
    event.preventDefault();
    const point=points.find(item=>item.id===choice.value);
    if (!dialog.open || submit.disabled || !point || !readCharger) return;
    submit.disabled=choice.disabled=true;
    const isCurrent=()=>dialog.open && form.onsubmit===apply;
    try {
      const charger=readCharger();
      const candidate=clone(map);
      const updated=candidate.floors.find(item=>item.id===level.id).objects.find(item=>item.id===point.id);
      updated.x=dockX.valueAsNumber;
      updated.y=dockY.valueAsNumber;
      applyPowerSettings(updated,charger);
      const validation=await api('/api/maps/validate',candidate);
      if (!isCurrent() || documentMap!==map || floor()!==level) return;
      if (!validation.valid) throw Error([...validation.structure,...validation.geometry].join('\n'));
      checkpoint();
      point.asset=updated.asset;
      point.x=updated.x;
      point.y=updated.y;
      applyPowerSettings(point,charger);
      selected=point.id;
      dirty();
      dialog.close();
      refresh();
      await compile();
      notice('停车充电设置已应用，请保存地图版本。');
    } catch (error) {
      if (isCurrent()) status.textContent=error.message;
    } finally {
      if (isCurrent()) submit.disabled=choice.disabled=false;
    }
  };
  form.onsubmit=apply;
  update();
  dialog.showModal();
};
$('closeChargerSettings').onclick=()=>$('chargerSettings').close();

function addOtherProperties(form,level,object) {
  const service = object.kind==='service';
  const parkingNumber = object.kind==='parking'
    ? field(form,'停车点编号','obj-parking-number',parkingNumbers(level).get(object.id)) : null;
  if (parkingNumber) {parkingNumber.required=true;parkingNumber.maxLength=24;}
  const charger = parkingNumber && addChargerProperties(form,level,object,()=>parkingNumber.value.trim());
  const name = inspectorName(form,service?'服务点名称':'名称','obj-name',object);
  if (service) {
    const bed = level.objects.find(item=>item.kind==='bed' && item.id===object.bed_id);
    if (bed) {
      inspectorInfo(form,'床旁关联','已关联病床');
      inspectorInfo(form,'所属病房',bed.room_name||'未记录');
      inspectorInfo(form,'入住资料','巡查任务 → 床位管理');
    }
  }
  const room = object.kind==='door' ? field(form,'病房编号','obj-room-number',object.room_number) : null;
  if (room) {
    room.maxLength = 24;
    room.placeholder = '如 203，可留空';
  }
  const geometry = addGeometryFields(form,object);
  if (object.kind==='door' || (object.kind==='elevator' && object.wall_id)) {
    const wall = level.objects.find(item=>item.id===object.wall_id);
    inspectorInfo(form,'所属墙体',wall?.name||(wall?'墙体':'未关联'));
  }
  const models = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = '车型通行限制';
  models.append(summary);
  const modelChoices = configuration.models.map((model,index)=>{
    const input = field(models,model.name||'车型 '+(index+1),'obj-model-'+index,'','checkbox');
    input.checked = (object.models||[]).includes(model.id);
    return [model.id,input];
  });
  form.append(models);
  return () => {
    const roomNumber = room?.value.trim();
    const number = parkingNumber?.value.trim();
    const chargerSettings = charger ? charger() : null;
    if (parkingNumber) {
      if (!number || number.length>24) throw Error('停车点编号须为 1 至 24 个字符');
      if ([...parkingNumbers(level)].some(([id,value])=>id!==object.id && value.toLowerCase()===number.toLowerCase())) {
        throw Error('本楼层已存在这个停车点编号');
      }
    }
    if (room) {
      const error = roomNumberError(level,roomNumber,object.id);
      if (error) throw Error(error);
    }
    const original = clone(object);
    Object.assign(object,geometry(),{name:name.value.trim()});
    if (number) object.parking_number = number;
    if (charger) applyPowerSettings(object,chargerSettings);
    if (roomNumber) object.room_number = roomNumber;
    else if (room) delete object.room_number;
    const known = new Set(modelChoices.map(([id])=>id));
    object.models = [...(object.models||[]).filter(id=>!known.has(id)),
      ...modelChoices.filter(([,input])=>input.checked).map(([id])=>id)];
    if (typeof attachedMove==='function') attachedMove(original,object);
    else moveDoors(original,object);
  };
}
function inspector() {
  const target = $('inspector');
  target.replaceChildren();
  const level = floor();
  const object = level.objects.find(item=>item.id===selected);
  if (!object) {
    target.textContent='选择画布对象';
    return;
  }
  if (['elevator','waiting','exit'].includes(object.kind)) {
    const entry=object.elevator_id?level.objects.find(item=>item.id===object.elevator_id):object;
    const lift=documentMap.elevators.find(item=>item.id===entry?.lift_id);
    target.textContent=lift?.name||'电梯井道';
    if (lift && !replay) {
      const edit=document.createElement('button');
      edit.type='button';
      edit.textContent='编辑电梯井道';
      edit.onclick=()=>openWardShaft(lift.id);
      target.append(edit);
    }
    return;
  }
  const title = document.createElement('p');
  title.textContent = object.kind==='bed'?'病床资料':object.kind==='service'?'服务点资料':labels[object.kind];
  const form = document.createElement('form');
  inspectorInfo(form,'楼层',level.name);
  const apply = object.kind==='bed'
    ? addBedProperties(form,level,object,level.objects.filter(item=>item.kind==='service' && item.bed_id===object.id))
    : addOtherProperties(form,level,object);
  const save = document.createElement('button');
  save.type = 'submit';
  save.textContent = '应用属性';
  save.disabled = !!replay;
  form.append(save);
  form.onsubmit = async event => {
    event.preventDefault();
    if (replay || floor()!==level || selected!==object.id) return;
    if ([...form.querySelectorAll('input[required]')].some(input=>!input.disabled && !String(input.value).trim())) {
      notice('请填写必填属性');
      return;
    }
    try {
      checkpoint();
      apply();
      dirty();
      refresh();
      await compile();
    } catch (error) {notice(error.message);}
  };
  target.append(title,form);
}
function moveDoors(before,after) {
  if(before.kind!=='wall')return;
  const old=(before.rotation||0)*Math.PI/180,newAngle=(after.rotation||0)*Math.PI/180;
  for(const door of floor().objects.filter(o=>o.wall_id===before.id && ['door','elevator'].includes(o.kind))){
    const entranceBefore=door.kind==='elevator' ? clone(door) : null;
    const dx=door.x-before.x,dy=door.y-before.y;
    const x=dx*Math.cos(old)+dy*Math.sin(old),y=-dx*Math.sin(old)+dy*Math.cos(old);
    door.x=after.x+x*Math.cos(newAngle)-y*Math.sin(newAngle);door.y=after.y+x*Math.sin(newAngle)+y*Math.cos(newAngle);
    door.rotation=after.rotation+(entranceBefore && after.height>after.width?90:0);
    if (entranceBefore) attachedMove(entranceBefore,door);
  }
}
function containsPoint(object,pos) {
  const angle=(object.rotation||0)*Math.PI/180;
  const dx=pos[0]-object.x, dy=pos[1]-object.y;
  const sin=Math.sin(angle), cos=Math.cos(angle);
  return Math.abs(dx*cos+dy*sin)<=Math.max(.15,object.width/2) &&
    Math.abs(-dx*sin+dy*cos)<=Math.max(.15,object.height/2);
}
function hit(pos,filter=()=>true) {
  return floor().objects.findLast(object=>filter(object) && containsPoint(object,pos));
}
canvas.onpointerdown=event=>{
  if(replay)return;const pos=world(event);
  if(calibration){calibration.push(pos);if(calibration.length===2){const measured=Math.hypot(calibration[1][0]-calibration[0][0],calibration[1][1]-calibration[0][1]);if(measured>.001){checkpoint();floor().background.width_m*=Number($('calibrationDistance').value)/measured;dirty();draw();notice('底图比例已标定');}calibration=null;}return;}
  const kind=$('tool').value;
  if(kind==='select'){const obj=hit(pos);selected=obj?.id;inspector();if(obj){checkpoint();dragging={object:obj,position:pos,original:clone(obj)};canvas.setPointerCapture(event.pointerId);}draw();return;}
  const parent=floor().objects.find(o=>o.id===selected);
  if(kind==='door'&&parent?.kind!=='wall'){notice('先选择墙，再选择门工具');return;}
  checkpoint();const sizes={wall:[4,.2],door:[1,.2],bed:[1,2],furniture:[1,1],parking:[.25,.25],service:[.25,.25],forbidden:[2,2],one_way:[3,1.5]};
  const obj={id:uid(),kind,x:snap(pos[0]),y:snap(pos[1]),width:sizes[kind][0],height:sizes[kind][1],rotation:0,name:labels[kind]};
  if(kind==='door'){Object.assign(obj,{wall_id:parent.id,x:parent.x,y:parent.y,rotation:parent.rotation,height:parent.height});}
  if(kind==='service'&&parent?.kind==='bed')obj.bed_id=parent.id;
  floor().objects.push(obj);selected=obj.id;$('tool').value='select';dirty();refresh();compile().catch(e=>notice(e.message));
};
canvas.onpointermove=event=>{if(!dragging)return;const pos=world(event),obj=dragging.object,before=clone(obj);obj.x=snap(dragging.original.x+pos[0]-dragging.position[0]);obj.y=snap(dragging.original.y+pos[1]-dragging.position[1]);moveDoors(before,obj);dirty();draw();};
canvas.onpointerup=()=>{if(dragging){dragging=null;inspector();compile().catch(e=>notice(e.message));}};
function closeFloorNameForm() {
  $('floorNameForm').hidden = true;
  $('renameFloor').setAttribute('aria-expanded','false');
}
function renderFloorTabs() {
  const active = floor();
  const deletion = $('deleteFloor');
  deletion.disabled = !!replay || documentMap.floors.length<=1;
  deletion.title = replay ? '回放模式下无法编辑楼层' : deletion.disabled
    ? '地图至少保留一个楼层' : '删除当前楼层：'+active.name;
  const activeFloor = documentMap.id+'@'+active.id;
  if ($('floorTabs').dataset.active !== activeFloor) {
    closeFloorNameForm();
    $('floorTabs').dataset.active = activeFloor;
  }
  const activeLabel = buildingOverview ? '整栋楼 · '+documentMap.floors.length+' 层' : '当前楼层 · '+active.name;
  if ($('canvasFloor').textContent!==activeLabel) $('canvasFloor').textContent = activeLabel;
  const tabs = $('floorTabs');
  const signature = JSON.stringify(documentMap.floors.map(f=>[f.id,f.name]));
  if (tabs.dataset.floors!==signature) {
    tabs.replaceChildren();
    for (const [index,level] of documentMap.floors.entries()) {
      const button = document.createElement('button');
      button.type = 'button';
      button.dataset.floor = level.id;
      button.textContent = (index+1)+'F';
      button.setAttribute('aria-label',level.name);
      button.title = level.name;
      button.onclick = () => {
        if ($('floor').value===level.id && !buildingOverview) return;
        $('floor').value = level.id;
        $('floor').onchange();
      };
      tabs.append(button);
    }
    tabs.dataset.floors = signature;
  }
  for (const button of tabs.children) {
    const current = !buildingOverview && button.dataset.floor===active.id;
    button.setAttribute('aria-pressed',String(current));
  }
}
$('floor').onchange=()=>{
  window.closeWardWalk?.(false);
  if (buildingOverview) setBuildingOverview(false);
  Object.assign(camera,cameraDefaults);
  selected = null;
  closeFloorNameForm();
  refresh();
};
$('renameFloor').onclick=()=>{
  if (!documentMap || replay) return;
  $('floorNameForm').hidden = false;
  $('renameFloor').setAttribute('aria-expanded','true');
  $('floorName').value = floor().name;
  $('floorName').focus();
  $('floorName').select();
};
$('cancelFloorRename').onclick=closeFloorNameForm;
$('floorNameForm').onsubmit=event=>{
  event.preventDefault();
  if (!documentMap || replay) return;
  const name = $('floorName').value.trim();
  if (!name) {
    notice('请输入楼层名称');
    return;
  }
  if (name!==floor().name) {
    checkpoint();
    floor().name = name;
    dirty();
    refresh();
  }
  closeFloorNameForm();
};

action('blank',async()=>{checkpoint();documentMap=await api('/api/maps/blank',{name:'自定义病区'});selected=null;compiled=[];refresh();});
action('saveMap',async()=>{documentMap=await api('/api/maps/save',documentMap);versions=await api('/api/maps');mapOptions();refresh();notice('已保存版本 '+documentMap.version+'，历史运行继续使用原版本');});
function mapVersionKey(map) {
  return map.id+'@'+map.version;
}
function isAvailableMapVersion(map) {
  return !!map.version && versions.some(version=>mapVersionKey(version)===mapVersionKey(map));
}
function isHospitalTemplate(map) {
  return map.template===true;
}
function mapDisplayName(map) {
  return (map.version && versions.find(item=>mapVersionKey(item)===mapVersionKey(map))?.display_name)
    || map.display_name || map.name;
}
let mapNameTarget = null;
function closeMapNameForm() {
  mapNameTarget = null;
  $('mapNameForm').hidden = true;
  $('renameMap').setAttribute('aria-expanded','false');
}
function syncMapOption() {
  const saved = $('mapList');
  const overview = $('overviewMapList');
  const templates = $('mapTemplateList');
  const key = documentMap.version ? mapVersionKey(documentMap) : '';
  const available = isAvailableMapVersion(documentMap);
  const unavailable = !!key && !available;
  const template = isHospitalTemplate(documentMap);
  if (mapNameTarget && (mapNameTarget.map!==documentMap || mapNameTarget.version!==documentMap.version || replay || unavailable)) {
    closeMapNameForm();
  }
  $('renameMap').disabled = !!replay || unavailable;
  $('openMapManager').disabled = !!replay;
  saved.value = available && !template ? key : '';
  overview.value = saved.value;
  $('overviewBeds').href = saved.value
    ? '/beds?' + new URLSearchParams({map_id:documentMap.id,version:documentMap.version})
    : '/beds';
  $('mapCanvasPanel').classList.toggle('empty-ward',!key && overview.options.length<=1 &&
    !documentMap.floors.some(level=>level.objects.length));
  overview.disabled = !!replay || overview.options.length<=1;
  if (overview.options[0]) {
    const name=mapDisplayName(documentMap)||'未命名病区';
    overview.options[0].textContent = overview.value ? '选择已保存地图' :
      !key ? name+' · 草稿' : template ? name+' · 模板' : name;
  }
  templates.value = available && template ? key : '';
  if (saved.options[0]) {
    let label = saved.options.length>1 ? '选择已保存地图' : '暂无已保存地图';
    if (replay) label = '回放中的地图';
    else if (!key) label = '当前为未保存草稿';
    else if (unavailable && !template) label = '当前版本已移出列表';
    saved.options[0].textContent = label;
  }
  if (templates.options[0]) {
    templates.options[0].textContent = unavailable && template ? '当前模板已移出列表' :
      templates.options.length>1 ? '选择地图模板' : '暂无地图模板';
  }
  saved.disabled = !!replay || saved.options.length<=1;
  templates.disabled = !!replay || templates.options.length<=1;
  $('useMapTemplate').disabled = !!replay || !template || !available;
  $('saveMap').textContent = template ? '保存为地图' : '保存新版本';
}
function mapOptions() {
  const idsByName = new Map(), savedLabelCounts = new Map();
  for (const map of versions) {
    const name=map.display_name||map.name;
    if (!idsByName.has(name)) idsByName.set(name,new Set());
    idsByName.get(name).add(map.id);
    if (!isHospitalTemplate(map)) {
      const label=name+' · v'+map.version;
      savedLabelCounts.set(label,(savedLabelCounts.get(label)||0)+1);
    }
  }
  const templates = [], saved = [], overview = [];
  const sorted = [...versions].sort((a,b)=>a.id.localeCompare(b.id) || b.version-a.version);
  for (const map of sorted) {
    const name=map.display_name||map.name;
    const suffix = idsByName.get(name).size>1 ? ' · '+map.id.slice(0,8) : '';
    if (isHospitalTemplate(map)) templates.push([mapVersionKey(map),name+suffix]);
    else {
      saved.push([mapVersionKey(map),name]);
      const label=name+' · v'+map.version;
      overview.push([mapVersionKey(map),savedLabelCounts.get(label)>1 ? label+' · '+map.id.slice(0,8) : label]);
    }
  }
  options('mapList',[['','选择已保存地图'],...saved]);
  options('mapTemplateList',[['','选择地图模板'],...templates]);
  options('overviewMapList',[['','选择已保存地图'],...overview]);
  for (const id of ['mapList','mapTemplateList','overviewMapList']) $(id).options[0].disabled = true;
  syncMapOption();
}

let archivedMapCatalog = [], mapManagerBusy = false;

async function loadSavedMaps() {
  versions = await api('/api/maps');
  if (documentMap) {
    mapOptions();
    if (typeof renderWorkbench==='function') renderWorkbench();
  }
}

async function loadArchivedMaps() {
  const catalog = await api('/api/maps/manage');
  archivedMapCatalog = catalog.filter(map=>map.status==='archived');
}

function createMapManager(panel, status) {
  const search = panel.querySelector('[data-map-search]');
  const selectAll = panel.querySelector('[data-map-select-all]');
  const count = panel.querySelector('[data-map-count]');
  const feedback = panel.querySelector('[data-map-feedback]');
  const empty = panel.querySelector('[data-map-empty]');
  const rows = panel.querySelector('tbody');
  const buttons = [...panel.querySelectorAll('[data-map-operation]')];
  const selected = new Set();
  const saved = status==='active';
  let loaded = false;

  function visibleMaps() {
    const query = search.value.trim().toLowerCase();
    const catalog = saved
      ? versions.filter(map=>!isHospitalTemplate(map)).map(map=>({...map,name:map.display_name||map.name}))
      : archivedMapCatalog;
    return catalog.filter(map=>`${map.name} ${map.id} v${map.version}`.toLowerCase().includes(query))
      .sort((a,b)=>a.name.localeCompare(b.name,'zh-CN') || a.id.localeCompare(b.id) || b.version-a.version);
  }

  function updateControls(visible) {
    selectAll.disabled = mapManagerBusy || !visible.length;
    selectAll.checked = !!visible.length && selected.size===visible.length;
    selectAll.indeterminate = selected.size>0 && selected.size<visible.length;
    count.textContent = `已选 ${selected.size} / ${visible.length} 个版本`;
    search.disabled = mapManagerBusy;
    for (const button of buttons) button.disabled = mapManagerBusy || !selected.size;
  }

  function render() {
    const visible = visibleMaps();
    rows.replaceChildren(...visible.map(map=>{
      const row = document.createElement('tr');
      const key = mapVersionKey(map);
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.id = panel.id+'-'+key;
      checkbox.checked = selected.has(key);
      checkbox.disabled = mapManagerBusy;
      checkbox.setAttribute('aria-label', `${map.name} · ${map.id} · v${map.version}`);
      checkbox.onchange = ()=>{
        if (checkbox.checked) selected.add(key);
        else selected.delete(key);
        updateControls(visible);
      };
      row.insertCell().append(checkbox);
      const label = document.createElement('label');
      label.htmlFor = checkbox.id;
      label.textContent = map.name;
      const identity = document.createElement('div');
      identity.className = 'muted';
      identity.textContent = map.id;
      row.insertCell().append(label, identity);
      row.insertCell().textContent = 'v'+map.version;
      return row;
    }));
    empty.hidden = !!visible.length || mapManagerBusy || !loaded;
    empty.textContent = search.value.trim() ? '没有匹配的地图版本。' :
      status==='active' ? '暂无已保存地图。' : '暂无已归档地图。';
    updateControls(visible);
  }

  async function refresh({resetSearch=false}={}) {
    if (mapManagerBusy) return;
    if (resetSearch) search.value = '';
    clearMapManagerSelections();
    loaded = false;
    feedback.textContent = '正在读取地图版本…';
    mapManagerBusy = true;
    renderMapManagers();
    try {
      await (saved ? loadSavedMaps() : loadArchivedMaps());
      loaded = true;
      feedback.textContent = '';
    } catch (error) {
      feedback.textContent = error.status===404 && !saved
        ? '当前服务缺少地图归档接口。请重启工作台服务后重试。'
        : '读取失败。'+error.message;
    } finally {
      mapManagerBusy = false;
      renderMapManagers();
    }
  }

  async function manage(operation) {
    const maps = visibleMaps().filter(map=>selected.has(mapVersionKey(map)));
    if (mapManagerBusy || !maps.length) return;
    if (operation==='delete' && !confirm(`永久删除选中的 ${maps.length} 个地图版本？删除后无法恢复。`)) return;
    const label = {archive:'归档',restore:'恢复',delete:'永久删除'}[operation];
    mapManagerBusy = true;
    feedback.textContent = '正在'+label+'…';
    renderMapManagers();
    let result;
    try {
      result = await api('/api/maps/manage',{
        action:operation,versions:maps.map(map=>({map_id:map.id,version:map.version}))
      });
      clearMapManagerSelections();
      await Promise.all([loadSavedMaps(),loadArchivedMaps()]);
      feedback.textContent = result.changed ? `已${label} ${result.changed} 个地图版本。` : '选中的版本状态已经更新。';
      if (result.cleanup_pending) feedback.textContent += '部分文件暂时无法清理，服务重启时会重试。';
    } catch (error) {
      feedback.textContent = !result && error.status===404
        ? '当前服务缺少地图批量操作接口。请重启工作台服务后重试。'
        : (result ? '操作已提交，刷新列表失败。' : '操作失败。')+error.message;
    } finally {
      mapManagerBusy = false;
      renderMapManagers();
    }
  }

  search.oninput = ()=>{
    selected.clear();
    feedback.textContent = '';
    render();
  };
  selectAll.onchange = ()=>{
    selected.clear();
    const visible = visibleMaps();
    if (selectAll.checked) for (const map of visible) selected.add(mapVersionKey(map));
    render();
  };
  for (const button of buttons) button.onclick = ()=>manage(button.dataset.mapOperation);
  return {refresh,render,clearSelection:()=>selected.clear()};
}

const savedMapManager = createMapManager($('mapBatchManager'),'active');
const archivedMapManager = createMapManager($('mapManager'),'archived');

function clearMapManagerSelections() {
  savedMapManager.clearSelection();
  archivedMapManager.clearSelection();
}

function renderMapManagers() {
  savedMapManager.render();
  archivedMapManager.render();
}

async function openMapVersion(event) {
  window.closeWardWalk?.(false);
  const version = versions.find(map=>mapVersionKey(map)===event.target.value);
  if (!version || replay) return;
  checkpoint();
  const map=clone(version);
  delete map.display_name;
  documentMap=map;
  selected = null;
  preview = [];
  compiled = [];
  setBuildMode('select');
  const view=document.body.dataset.workspaceView;
  if (['overview','map','monitor'].includes(view)) setBuildingOverview(true);
  refresh();
  if (view==='overview') notice('');
  else notice('已切换至 '+mapDisplayName(version)+' v'+version.version+'。'+(version.description || '')+
    (isHospitalTemplate(version) ? '点击「从此模板建图」创建独立草稿。' : ''));
  try {
    await compile();
  } catch (error) {
    if (documentMap===map) notice('地图已切换，几何加载失败：'+error.message);
  }
}
$('overviewMapList').onchange = openMapVersion;
$('mapList').onchange = openMapVersion;
$('mapTemplateList').onchange = openMapVersion;
$('renameMap').onclick = () => {
  if (!documentMap || replay) return;
  mapNameTarget = {map:documentMap,version:documentMap.version};
  $('mapName').value = mapDisplayName(documentMap);
  $('mapNameForm').hidden = false;
  $('renameMap').setAttribute('aria-expanded','true');
  $('mapName').focus();
  $('mapName').select();
};
$('cancelMapName').onclick = closeMapNameForm;
$('mapNameForm').onsubmit = async event => {
  event.preventDefault();
  const target = mapNameTarget;
  if (!target || $('confirmMapName').disabled) return;
  const name = $('mapName').value.trim();
  if (!name || name.length>60) {notice('名称应为 1 至 60 个字符');return;}
  if (!target.version) {
    checkpoint();
    documentMap.name = name;
    delete documentMap.display_name;
    closeMapNameForm();
    syncMapOption();
    notice('草稿已改名。点击「保存新版本」保留名称。');
    return;
  }
  $('confirmMapName').disabled = true;
  try {
    const renamed = await api('/api/maps/rename',{map_id:target.map.id,version:target.version,name});
    const version = versions.find(item=>item.id===renamed.map_id && item.version===renamed.version);
    if (version) version.display_name = renamed.display_name;
    if (mapNameTarget===target) closeMapNameForm();
    mapOptions();
    notice('版本名称已保存为「'+renamed.display_name+'」。');
  } catch (error) {notice(error.message);}
  finally {$('confirmMapName').disabled = false;}
};
function draftFromTemplate(template) {
  const draft = normalizeElevatorMap(clone(template));
  draft.id = uid();
  draft.name = mapDisplayName(template)+'（自定义）';
  delete draft.display_name;
  draft.version = 0;
  delete draft.template;
  delete draft.digest;
  const floorIds = new Map(draft.floors.map(level=>[level.id,uid()]));
  const allObjectIds=new Map(draft.floors.map(level=>[level.id,new Map(level.objects.map(object=>[object.id,uid()]))]));
  for (const level of draft.floors) {
    const objectIds = allObjectIds.get(level.id);
    level.id = floorIds.get(level.id);
    for (const object of level.objects) {
      clearCopiedPatient(object);
      object.id = objectIds.get(object.id);
      for (const key of ['wall_id','bed_id','waiting_id','exit_id','elevator_id']) {
        if (objectIds.has(object[key])) object[key] = objectIds.get(object[key]);
      }
      if (Array.isArray(object.service_floors)) {
        object.service_floors = object.service_floors.map(id=>floorIds.get(id) || id);
      }
    }
  }
  remapTemplateLifts(draft,floorIds,allObjectIds);
  return draft;
}
action('useMapTemplate',async()=>{
  if (replay || !isAvailableMapVersion(documentMap) || !isHospitalTemplate(documentMap)) return;
  checkpoint();
  documentMap = draftFromTemplate(documentMap);
  selected = null;
  compiled = [];
  setBuildMode('select');
  dirty();
  refresh();
  const result = await compile();
  if (result?.valid) notice('已从模板创建独立草稿。调整布局后点「保存新版本」。');
});
action('exportIfc',async()=>{
  const name=documentMap.name||'map';
  const response=await fetch('/api/maps/export-ifc',{
    method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({map:documentMap,name})
  });
  if (!response.ok) {
    const error=await response.json().catch(()=>({}));
    throw Error(error.error||'IFC 导出失败');
  }
  const link=document.createElement('a');
  link.href=URL.createObjectURL(await response.blob());
  link.download=name+'.ifc';
  link.click();
  URL.revokeObjectURL(link.href);
});
action('exportMap',()=>{const url=URL.createObjectURL(new Blob([JSON.stringify(documentMap,null,2)],{type:'application/json'}));const link=document.createElement('a');link.href=url;link.download=documentMap.id+'.json';link.click();URL.revokeObjectURL(url);});
$('importMap').onchange=async event=>{try{const data=JSON.parse(await event.target.files[0].text());const check=await api('/api/maps/validate',data);if(!check.valid){notice(check);return;}checkpoint();documentMap=data;dirty();refresh();await compile();}catch(error){notice(error.message);}};
action('addFloor',()=>{checkpoint();const f={id:'F-'+uid().slice(0,8),name:'楼层 '+(documentMap.floors.length+1),width:20,height:16,objects:[],background:null};documentMap.floors.push(f);dirty();refresh();$('floor').value=f.id;refresh();});
action('copyFloor',async()=>{checkpoint();documentMap=await api('/api/maps/copy-floor',{map:documentMap,floor_id:floor().id});dirty();refresh();$('floor').value=documentMap.floors.at(-1).id;refresh();await compile();});
action('pickBackground',()=>$('background').click());
$('background').onchange=async event=>{
  const file=event.target.files[0];
  if (!file) return;
  event.target.value='';
  const level=floor(), revision=compileRevision;
  try {
    const image=await new Promise((resolve,reject)=>{
      const reader=new FileReader();
      reader.onload=()=>resolve(reader.result);
      reader.onerror=()=>reject(reader.error);
      reader.readAsDataURL(file);
    });
    const result=await api('/api/maps/plan-bounds',{image});
    if (result.error) throw Error(result.error);
    if (floor()!==level || revision!==compileRevision || replay) return;
    checkpoint();
    if (!level.objects.length) {
      level.width=result.width_m;
      level.height=result.height_m;
      level.area_defined=true;
      delete level.outline;
    }
    level.background={...result.background,name:file.name};
    dirty();
    refresh();
    await compile();
    setExtractStatus('底图已载入，可标定比例或开始建模。');
  } catch(error) {
    notice(error.message);
    setExtractStatus(error.message);
  }
};
function updatePlanStatus(){
  const bgStatus=$('bgStatus'), bgName=$('bgName');
  if(!bgStatus||!documentMap||!documentMap.floors||!documentMap.floors.length)return;
  const f=floor(), bg=f.background;
  $('model3dLink').href=documentMap.version
    ? '/model3d?'+new URLSearchParams({map_id:documentMap.id,version:documentMap.version})
    : '/model3d';
  if(bg&&bg.data){
    bgStatus.textContent=`已加载：${bg.name||'底图'}（约 ${f.width} × ${f.height} m）`;
    bgStatus.classList.remove('muted');
    if(bgName)bgName.textContent=bg.name||'已选择图片';
  }else{
    bgStatus.textContent='尚未选择底图';
    bgStatus.classList.add('muted');
    if(bgName)bgName.textContent='未选择图片';
  }
}
function setExtractStatus(text,muted=true){
  const el=$('extractStatus');
  if(!el)return;
  el.textContent=text;
  el.classList.toggle('muted',muted);
}
action('calibrate',()=>{if(!floor().background)throw Error('请先上传底图');calibration=[];notice('依次点击底图上已知距离的两个点');});
action('clearBackground',()=>{checkpoint();floor().background=null;dirty();draw();updatePlanStatus();});
async function runExtraction(){
  const level=floor(), revision=compileRevision;
  const bg=floor().background;
  if (!bg?.data) throw Error('请先选择一张平面图');
  const useDetect=$('useDetect')?.checked ?? false;
  const useVlm=$('useCloudVLM')?.checked ?? false;
  const source=useVlm?'vlm':'local';
  notice(source==='vlm'?'正在云端识别平面图，约需 1–3 分钟，请耐心等待…':'正在识别平面图，请稍候…');
  setExtractStatus(source==='vlm'?'正在云端识别平面图，约需 1–3 分钟…':'正在识别平面图，请稍候…',true);
  let result;
  $('extractPlan').disabled=true;
  try{
    result=await api('/api/maps/extract-plan',{image:bg.data,width_m:bg.width_m,name:documentMap.name||'平面图草案',detect:useDetect,source});
  }catch(error){ notice('识别失败：'+error.message); setExtractStatus('识别失败：'+error.message,true); return; }
  finally { $('extractPlan').disabled=false; }
  if (floor()!==level || revision!==compileRevision || replay) {
    setExtractStatus('地图已更改，请在目标楼层重新建模。');
    return;
  }
  const s=result.stats;
  let counts=`识别到 ${s.walls} 段墙、${s.doors||0} 个门、${s.beds} 张床、${s.furniture} 件家具`;
  if(useVlm){
    counts+=result.source==='vlm'?'；云端视觉模型识别':'；云端未成功，已回退本地几何法';
  }
  if(useDetect && result.source!=='vlm'){
    counts+=result.detect?`；深度学习检出 ${s.detected||0} 件`:'（深度学习模型未就绪，已退回纯几何法）';
  }
  if(level.objects.length && !window.confirm(counts+'。将替换本层手绘对象，其他楼层保留，是否继续？'))return;
  checkpoint();
  const draft=result.map.floors[0];
  const f=floor();
  f.objects=draft.objects;
  if(draft.background&&!draft.background.name)draft.background.name=f.background?.name;
  f.background=draft.background||f.background;
  f.width=draft.width;f.height=draft.height;f.area_defined=true;
  if(Array.isArray(draft.outline)&&draft.outline.length>=3)f.outline=draft.outline;
  else delete f.outline;
  selected=null;compiled=[];preview=[];
  dirty();refresh();
  await compile();
  notice(counts+(s.note?'。'+s.note:''));
  setExtractStatus(counts+(s.note?'。'+s.note:''),false);
}
action('extractPlan',()=>runExtraction());
action('preview',async()=>{
  const result=await api('/api/preview',{map:documentMap,...configuration});
  preview=result.results.flatMap(row=>row.segments||[row]);
  $('previewResult').textContent=result.results.map(row=>
    `${row.robot_id} / ${row.model_id} → ${row.service_id}：${row.reason}`).join('\n');
  notice(result.validation);
  draw();
});
function configOptions(focusVehicleId) {
  const vehicle = $('instance').value;
  refreshModelOptions();
  options('instance',[['',''],...configuration.instances.map(i=>[i.id,i.id])],vehicle);
  options('assignedRobot',[['','自动分配'],...configuration.instances.filter(i=>i.enabled!==false && i.parking_id).map(i=>[i.id,i.id])]);
  configuration.templates ??= [];
  options('template',configuration.templates.flatMap((t,i)=>compatibleTask(t.task)?[[String(i),t.name]]:[]));
  $('useTemplate').disabled=!$('template').options.length;
  instanceForm();
  renderFleetQueue(focusVehicleId);
}

const capabilityNames = {patrol:'病区巡查',vitals:'体征采样'};
const modelBasics = {width:'车宽（米）',length:'车长（米）',speed:'最高速度（米/秒）',margin:'车身额外留距（米）'};
const modelMotion = {acceleration:'起步加速度（米/秒²）',deceleration:'刹车减速度（米/秒²）',angular_speed:'转向速度（弧度/秒）'};
function numericSetting(parent,label,id,value,min,max) {
  const input=field(parent,label,id,value,'number');
  input.step='any';
  input.min=String(min);
  if (max!==undefined) input.max=String(max);
  return input;
}
function setModelEditorVisible(visible) {
  $('modelEditor').hidden=!visible;
  $('newModel').setAttribute('aria-expanded',String(visible && !!modelDraft));
}
const sensorFields={range:['测距范围（米）',.5,20],frequency:['测距更新（次/秒）',1,30],
  fov:['测距视野（度）',45,360],rays:['射线数量',9,181],noise:['测距噪声（米）',0,.5],
  dropout:['丢测概率',0,1],delay:['测距延迟（秒）',0,3],ttl:['观测有效期（秒）',.25,10]};
function readRobotAppearance() {
  return {body:$('model-appearance-body').value,height:Number($('model-appearance-height').value),
    color:$('model-appearance-color').value};
}

function addModelAppearance(form,model) {
  const appearance=wardRobotBody(model);
  const group=document.createElement('fieldset');
  group.className='model-appearance';
  const legend=document.createElement('legend');
  legend.textContent='车身建模';
  group.append(legend);
  const body=inspectorChoice(group,'车身类型',Object.entries(wardRobotPresets).map(
    ([key,preset])=>[key,preset.label]),appearance.body);
  body.id='model-appearance-body';
  numericSetting(group,'外观总高（米）','model-appearance-height',appearance.height,.2,2);
  field(group,'车身颜色','model-appearance-color',appearance.color,'color');
  const preview=document.createElement('canvas');
  preview.width=288;
  preview.height=170;
  preview.setAttribute('aria-label','当前车型三维预览');
  group.append(preview);
  form.append(group);
  const drawPreview=()=>{
    const candidate={...model,appearance:readRobotAppearance()};
    for (const key of ['width','length']) {
      const value=Number($('model-'+key).value);
      if (value>0 && Number.isFinite(value)) candidate[key]=value;
    }
    candidate.appearance.height=Math.max(.2,Math.min(2,candidate.appearance.height));
    drawWardModelPreview(preview,candidate);
  };
  group.addEventListener('input',drawPreview);
  for (const key of ['width','length']) $('model-'+key).addEventListener('input',drawPreview);
  drawPreview();
}

function modelForm() {
  const model=modelDraft || configuration.models.find(item=>item.id===$('model').value);
  const form=$('modelForm');
  form.replaceChildren();
  setModelEditorVisible(!!model && (!modelDraft || !modelDraftCollapsed));
  $('cancelModel').hidden=!modelDraft;
  $('deleteModel').hidden=!!modelDraft;
  $('saveModel').textContent=modelDraft?'确认创建车型':'保存车型';
  if (!model) return;
  field(form,'车型名称','model-name',model.name);
  for (const [key,label] of Object.entries(modelBasics)) {
    numericSetting(form,label,'model-'+key,model[key],0);
  }
  addModelAppearance(form,model);
  const turning=inspectorChoice(form,'行驶方式',[
    ['differential','先转向再行驶'],['holonomic','可横移']
  ],model.turning);
  turning.id='model-turning';
  const capabilities=document.createElement('fieldset');
  const legend=document.createElement('legend');
  legend.textContent='可执行的任务';
  capabilities.append(legend);
  for (const key of Object.keys(capabilityNames)) {
    const checkbox=field(capabilities,capabilityNames[key],'model-capability-'+key,'','checkbox');
    checkbox.checked=(model.capabilities||[]).includes(key);
  }
  form.append(capabilities);

  const advanced=document.createElement('details');
  const summary=document.createElement('summary');
  summary.textContent='运动与测距设置';
  advanced.append(summary);
  for (const [key,label] of Object.entries(modelMotion)) {
    numericSetting(advanced,label,'model-'+key,model[key],0);
  }
  for (const [key,[label,min,max]] of Object.entries(sensorFields)) {
    numericSetting(advanced,label,'model-sensor-'+key,model.sensors?.[key],min,max);
  }
  form.append(advanced);
}
function refreshModelOptions(id=$('model').value) {
  options('model',[['',''],...configuration.models.map(model=>[model.id,model.name||model.id])],id);
  modelForm();
  renderModelQueue();
}
function renderModelQueue(focusId) {
  if (!configuration) return;
  const queue=$('modelQueue');
  $('modelQueueButton').textContent='车型队列（'+configuration.models.length+' 种）';
  $('newModel').disabled=!!replay;
  $('saveModel').disabled=!!replay;
  $('deleteModel').disabled=!!replay;
  if (queue.hidden) return;
  queue.replaceChildren();
  if (!configuration.models.length) queue.textContent='还没有车型。';
  for (const model of configuration.models) {
    const button=document.createElement('button');
    button.type='button';
    button.textContent=model.name||model.id;
    const expanded=$('model').value===model.id;
    button.setAttribute('aria-expanded',String(expanded));
    button.setAttribute('aria-controls','modelEditor');
    button.onclick=()=>{
      if (modelChangePending) return;
      openModel(expanded?'':model.id,model.id);
      $('modelFeedback').textContent='';
    };
    queue.append(button);
    if (focusId===model.id) button.focus({preventScroll:true});
  }
}
function openModel(id, focusId) {
  modelDraft=null;
  $('model').value=id;
  modelForm();
  renderModelQueue(focusId);
}
function setModelQueueOpen(open) {
  $('modelQueue').hidden=!open;
  $('modelQueueButton').setAttribute('aria-expanded',String(open));
}
function modelAction(id, callback) {
  $(id).onclick=async()=>{
    if (modelChangePending || !configuration) return;
    modelChangePending=true;
    $('modelFeedback').textContent='';
    try {await callback();}
    catch (error) {$('modelFeedback').textContent=error.message;}
    finally {modelChangePending=false;}
  };
}
modelAction('modelQueueButton',()=>{
  setModelQueueOpen($('modelQueue').hidden);
  openModel('');
});
modelAction('newModel',async()=>{
  if (replay) return;
  if (modelDraft) {
    modelDraftCollapsed=!modelDraftCollapsed;
    setModelEditorVisible(!modelDraftCollapsed);
    return;
  }
  const defaults=configuration.models[0] || await api('/api/editor/models');
  modelDraft={...clone(defaults),id:'model-'+uid(),name:'新车型'};
  modelDraftCollapsed=false;
  setModelQueueOpen(false);
  $('model').value='';
  modelForm();
});
modelAction('cancelModel',()=>openModel(''));
function applyModelList(models, selectedId) {
  configuration.models=models;
  modelDraft=null;
  refreshModelOptions(selectedId);
  const instanceModel=$('instance-model_id');
  if (instanceModel) {
    options('instance-model_id',models.map(item=>[item.id,item.name||item.id]),instanceModel.value);
  }
  renderFleetQueue();
  renderWorkbench();
  draw();
}
modelAction('saveModel',async()=>{
  if (replay) return;
  const current=modelDraft || configuration.models.find(item=>item.id===$('model').value);
  if (!current) return;
  const creating=!!modelDraft;
  const model=clone(current);
  model.name=$('model-name').value.trim();
  if (!model.name) throw Error('请填写车型名称');
  for (const [key,label] of Object.entries({...modelBasics,...modelMotion})) {
    const input=$('model-'+key);
    const value=Number(input.value);
    if (!input.value.trim() || !Number.isFinite(value) || value<0 || (key!=='margin' && value===0)) {
      throw Error('请填写有效的'+label);
    }
    model[key]=value;
  }
  model.appearance=readRobotAppearance();
  if (model.appearance.height<.2 || model.appearance.height>2) throw Error('外观总高须在 0.2 至 2 米之间');
  model.turning=$('model-turning').value;
  model.capabilities=(model.capabilities||[]).filter(key=>!Object.hasOwn(capabilityNames,key));
  for (const key of Object.keys(capabilityNames)) {
    if ($('model-capability-'+key).checked) model.capabilities.push(key);
  }
  model.sensors ??= {};
  for (const [key,[label,min,max]] of Object.entries(sensorFields)) {
    const raw=$('model-sensor-'+key).value.trim();
    if (!raw) {delete model.sensors[key];continue;}
    const value=Number(raw);
    if (!Number.isFinite(value) || value<min || value>max || (key==='rays' && !Number.isInteger(value))) {
      throw Error(label+'须在 '+min+' 至 '+max+' 之间，射线数量须为整数');
    }
    model.sensors[key]=value;
  }
  const models=await api('/api/editor/models',{action:'save',model});
  applyModelList(models,creating?'':model.id);
  $('modelFeedback').textContent='车型已保存。';
});
modelAction('deleteModel',async()=>{
  if (replay || modelDraft) return;
  const id=$('model').value;
  const model=configuration.models.find(item=>item.id===id);
  if (!model) return;
  const used=configuration.instances.filter(item=>item.model_id===id);
  if (used.length) throw Error('车辆 '+used.map(item=>item.id).join('、')+' 正在使用该车型，请先为这些车辆更换车型。');
  if (documentMap.floors.some(level=>level.objects.some(object=>object.models?.includes(id)))) {
    throw Error('当前地图的通行限制使用了该车型，请先修改相关物件的允许车型。');
  }
  if (!confirm('删除车型「'+(model.name||id)+'」？')) return;
  const models=await api('/api/editor/models',{action:'delete',id});
  applyModelList(models,'');
  $('modelFeedback').textContent='车型已删除。';
});
function closeVehicleEditor() {
  vehicleDraft=null;
  $('instance').value='';
  $('instanceEditor').close();
}
function instanceForm() {
  const instance=vehicleDraft || configuration.instances.find(item=>item.id===$('instance').value);
  const form=$('instanceForm');
  form.replaceChildren();
  if (!instance) {
    if ($('instanceEditor').open) closeVehicleEditor();
    return;
  }
  $('instanceEditorTitle').textContent=vehicleDraft?'新增车辆实例':'编辑车辆 '+instance.id;
  $('instanceFeedback').textContent='';
  $('deleteInstance').hidden = !!vehicleDraft;
  $('deleteInstance').disabled = !!replay;
  $('saveInstance').disabled = !!replay;
  $('saveInstance').textContent = vehicleDraft?'确认创建车辆':'保存车辆实例';
  field(form,'车辆编号','instance-id',instance.id).autofocus=true;
  const model=inspectorChoice(form,'车型',configuration.models.map(item=>[item.id,item.name]),instance.model_id);
  model.id='instance-model_id';
  const color=inspectorChoice(form,'车身颜色',Object.entries(vehicleColors).map(([key,[label]])=>[key,label]),instance.color||'blue');
  color.id='instance-color';
  const floorChoice=inspectorChoice(form,'初始楼层',[
    ['','请选择楼层'],...documentMap.floors.map(level=>[level.id,level.name])
  ],instance.floor_id);
  floorChoice.id='instance-floor_id';
  const parkingChoice=inspectorChoice(form,'停车点',[],'');
  parkingChoice.id='instance-parking_id';
  const hintParking=document.createElement('p');
  hintParking.className='muted';
  hintParking.textContent='停车点由地图编辑器创建，每个停车点只能分配给一台车。';
  form.append(hintParking);
  const pose=field(form,'起点 x,y,角度','instance-pose',instance.pose.join(','));
  const updateParking=chosen=>{
    const level=documentMap.floors.find(item=>item.id===floorChoice.value);
    const candidates=level ? freeParkingPoints(level,configuration.instances.filter(item=>item!==instance)) : [];
    const numbers=level?parkingNumbers(level):new Map();
    const names=candidates.map(item=>[item.id,numbers.get(item.id)]);
    options('instance-parking_id',[['','待分配停车点'],...names],chosen);
    if (!parkingChoice.value) parkingChoice.value='';
  };
  updateParking(instance.parking_id);
  floorChoice.onchange=()=>updateParking('');
  parkingChoice.onchange=()=>{
    const location=documentMap.floors.find(level=>level.id===floorChoice.value)?.objects
      .find(object=>object.id===parkingChoice.value);
    if (location) pose.value=[location.x,location.y,0].join(',');
  };
  numericSetting(form,'初始电量（%）','instance-battery_percent',instance.battery_percent??100,0,100);
  numericSetting(form,'最低安全电量（%）','instance-safety_battery_percent',instance.safety_battery_percent??20,0,100);
  numericSetting(form,'停车充电阈值（%）','instance-parking_charge_percent',instance.parking_charge_percent??50,0,100);
  const hint=document.createElement('p');
  hint.className='muted';
  hint.textContent='停在自己的可充电车位且电量不高于阈值时充至 100%。安全电量加 5 个百分点和路线续航保护仍有效。保存车队配置后重新准备巡查生效。';
  form.append(hint);
  const enabled=field(form,'启用','instance-enabled','','checkbox');
  enabled.checked=instance.enabled!==false;
}
$('instanceEditor').addEventListener('cancel',event=>{
  event.preventDefault();
  closeVehicleEditor();
});
function freeParkingPoints(level,instances) {
  const reserved = new Set(instances.filter(item=>item.floor_id===level.id).map(item=>item.parking_id));
  return level.objects.filter(item=>item.kind==='parking' && !item.charger && !reserved.has(item.id));
}
function openVehicle(id) {
  if (replay) return;
  vehicleDraft=null;
  $('instance').value=id;
  if (!$('instance').value) return;
  instanceForm();
  $('instanceEditor').showModal();
}
function renderFleetQueue(focusId) {
  if (!documentMap || !configuration) return;
  const queue=$('fleetQueue');
  const button=$('fleetQueueButton');
  button.textContent='车辆队列（'+configuration.instances.length+' 台）';
  $('newInstance').disabled=!!replay;
  if (queue.hidden) return;
  const rows=$('fleetQueueList');
  rows.replaceChildren();
  if (!configuration.instances.length) {
    rows.textContent='还没有车辆。';
    return;
  }
  for (const instance of configuration.instances) {
    const level=documentMap.floors.find(item=>item.id===instance.floor_id);
    const parking=level?.objects.find(item=>item.kind==='parking' && !item.charger && item.id===instance.parking_id);
    const model=configuration.models.find(item=>item.id===instance.model_id);
    const entry=document.createElement('button');
    entry.type='button';
    entry.textContent=[instance.id,model?.name||'未选车型',level?.name||'未分配楼层',
      parking?parkingNumbers(level).get(parking.id)+(parking.parking_charge===false?' · 不充电':' · ≤ '+(instance.parking_charge_percent??50)+'% 充电'):'待分配停车点',
      vehicleColors[instance.color||'blue']?.[0]||'蓝色',instance.enabled===false?'停用':'已启用'].join(' · ');
    entry.disabled=!!replay;
    entry.setAttribute('aria-haspopup','dialog');
    entry.setAttribute('aria-controls','instanceEditor');
    entry.onclick=()=>openVehicle(instance.id);
    rows.append(entry);
    if (instance.id===focusId) entry.focus({preventScroll:true});
  }
}
function setFleetQueueOpen(open) {
  $('fleetQueue').hidden=!open;
  $('fleetQueueButton').setAttribute('aria-expanded',String(open));
}
action('fleetQueueButton',()=>{
  setFleetQueueOpen($('fleetQueue').hidden);
  renderFleetQueue();
});
action('newInstance',()=>{
  if (!documentMap || replay) return;
  const level=floor();
  const parking=freeParkingPoints(level,configuration.instances)[0];
  const model=configuration.models.find(item=>item.id===$('model').value) || configuration.models[0];
  if (!model) throw Error('请先添加车型');
  const ids=new Set(configuration.instances.map(item=>item.id));
  const usedSerials=[...ids].filter(id=>/^R[0-9]+$/.test(id)).map(id=>Number(id.slice(1)));
  const index=Math.max(configuration.robot_serial||0,0,...usedSerials)+1;
  vehicleDraft={id:'R'+index,model_id:model.id,floor_id:level.id,
    pose:parking?[parking.x,parking.y,0]:[0,0,0],parking_id:parking?.id||'',
    enabled:true,battery_percent:100,safety_battery_percent:20,color:'blue'};
  $('instance').value='';
  instanceForm();
  $('instanceEditor').showModal();
});
action('cancelInstance',closeVehicleEditor);
action('saveInstance',()=>{
  if (replay) return;
  const creating=!!vehicleDraft;
  const index=configuration.instances.findIndex(item=>item.id===$('instance').value);
  if (!creating && index<0) return;
  const instance={...(vehicleDraft||configuration.instances[index])};
  for (const key of ['id','model_id','floor_id','parking_id','color']) instance[key]=$('instance-'+key).value.trim();
  instance.pose=$('instance-pose').value.split(',').map(Number);
  instance.enabled=$('instance-enabled').checked;
  if (!instance.id || !instance.model_id) throw Error('请填写车辆编号并选择车型');
  if ((creating || instance.enabled) && !instance.parking_id) throw Error('请先选择初始楼层和停车点');
  if (instance.parking_id && !documentMap.floors.some(level=>level.id===instance.floor_id &&
      level.objects.some(point=>point.kind==='parking' && !point.charger && point.id===instance.parking_id))) {
    throw Error('请选择该楼层的停车点');
  }
  if (instance.parking_id && configuration.instances.some((item,i)=>i!==index &&
      item.floor_id===instance.floor_id && item.parking_id===instance.parking_id)) {
    throw Error('这个停车点已分配给另一台车，每个停车点只能停一台车。');
  }
  if (configuration.instances.some((item,i)=>item.id===instance.id && i!==index)) throw Error('车辆编号重复');
  for (const key of ['battery_percent','safety_battery_percent','parking_charge_percent']) {
    const raw=$('instance-'+key).value.trim(), value=Number(raw);
    if (!raw || !Number.isFinite(value) || value<0 || value>100) throw Error('电量和充电阈值须在 0 至 100% 之间');
    if(key==='safety_battery_percent'&&value>=100)throw Error('最低安全电量须小于 100%');
    instance[key]=value;
  }
  if (!Object.hasOwn(vehicleColors,instance.color)) throw Error('请选择车身颜色');
  checkpoint();
  editedFleetRunId=state?.run_id;
  if (creating) {
    configuration.instances.push(instance);
    if (/^R[0-9]+$/.test(instance.id)) {
      configuration.robot_serial=Math.max(configuration.robot_serial||0,Number(instance.id.slice(1)));
    }
  }
  else configuration.instances[index]=instance;
  closeVehicleEditor();
  configOptions(instance.id);
  draw();
  notice((creating?'车辆已创建。':'车辆配置已更新。')+'点「保存车队配置」后保留设置。');
},message=>{$('instanceFeedback').textContent=message;});
action('deleteInstance',()=>{
  if (!documentMap || replay) return;
  if (vehicleDraft) return;
  const id = $('instance').value;
  const index = configuration.instances.findIndex(instance=>instance.id===id);
  if (index<0) return;
  checkpoint();
  editedFleetRunId=state?.run_id;
  configuration.instances.splice(index,1);
  let updatedTemplates=0;
  for (const template of configuration.templates) {
    if (template.task?.robot_id!==id) continue;
    template.task.robot_id=null;
    updatedTemplates++;
  }
  closeVehicleEditor();
  configOptions();
  $('fleetQueueButton').focus({preventScroll:true});
  draw();
  const detail = updatedTemplates ? '。'+updatedTemplates+' 个关联任务模板已改为自动分配' : '';
  notice('已删除车辆 '+id+detail+'。点击「保存车队配置」保留变更。');
});
action('start',async()=>{
  if (!documentMap.version) throw Error('请先保存地图版本');
  if (!isAvailableMapVersion(documentMap)) throw Error('当前版本已移出列表。请恢复此版本、选择可用版本或保存新版本。');
  const request = {id:documentMap.id,version:documentMap.version,previousRun:state?.run_id};
  pendingRun = request;
  try {
    await api('/api/run',{map_id:request.id,version:request.version,models:configuration.models,instances:configuration.instances});
    notice('正在准备当前地图的巡查。');
  } catch (error) {
    if (pendingRun===request) pendingRun = null;
    throw error;
  }
});
const command=data=>api('/api/cmd',data);
action('pause',()=>command({action:'pause'}));action('resume',()=>command({action:'resume'}));$('speed').onchange=()=>command({action:'set_speed',speed:Number($('speed').value)}).catch(e=>notice(e.message));
action('endRun',async()=>{
  if (replay || pendingRun || pendingEndRun || !viewingCurrentRun() || !state.started) return;
  if (!confirm('结束本次巡查？巡查记录将保存，未完成的床位可在下次巡查继续。')) return;
  const request={runId:state.run_id};
  pendingEndRun=request;
  renderState();
  try {
    const result=await command({action:'end_run',run_id:request.runId});
    request.commandId=result.command_id;
  } catch (error) {
    if (pendingEndRun===request) pendingEndRun=null;
    renderState();
    throw error;
  }
});
const taskPriorityLabels={1:'高',0:'中','-1':'低'};
function taskPriorityLevel(priority) {
  return Math.sign(Number(priority)) || 0;
}
let nativeTasks=false;
function compatibleTask(task) {
  return !nativeTasks || (task?.service==='dwell' && !task.release && task.deadline==null && !task.capabilities?.length);
}
function configureTaskForm(capabilities) {
  nativeTasks=capabilities.engine==='zhongyi';
  if (!nativeTasks) {
    if (!capabilities.mqtt) $('serviceType').querySelector('[value=mqtt]').textContent='本地模拟采样';
    return;
  }
  for (const [key,value] of Object.entries({deadline:'',release:0,capabilities:'',count:1,period:0,serviceType:'dwell'})) {
    const input=$(key);
    input.value=value;
    input.disabled=true;
    input.closest('label').hidden=true;
  }
  $('scheduleHint').hidden=true;
  $('taskEngineHint').hidden=false;
  $('taskEngineHint').textContent='中医引擎 · 单次床旁停留，可选多个床位。启动巡查后自动下发。';
  $('sceneObstacleKind').replaceChildren(new Option('推车','cart'),new Option('随机行走人员','person'));
}
function taskFields(){return {content:$('content').value,service:$('serviceType').value,duration:Number($('duration').value),release:Number($('release').value),priority:Number($('priority').value),deadline:$('deadline').value===''?null:Number($('deadline').value),capabilities:list($('capabilities').value),robot_id:$('assignedRobot').value||null};}
action('saveTemplate',async()=>{configuration.templates.push({name:$('templateName').value||'任务模板',task:taskFields()});await api('/api/editor/config',configuration);configOptions();});
action('useTemplate',()=>{const task=configuration.templates[Number($('template').value)]?.task;if(!task||!compatibleTask(task)||!$('template').value)return;for(const key of ['content','duration','release','deadline'])$(key).value=task[key]??'';$('priority').value=String(taskPriorityLevel(task.priority));$('serviceType').value=task.service;$('capabilities').value=(task.capabilities||[]).join(',');$('assignedRobot').value=task.robot_id||'';});
function taskDestinations() {
  return documentMap.floors.flatMap(level=>level.objects.filter(object=>object.kind==='service')
    .map(service=>{
      const name=service.name||service.id;
      return {id:service.id, floorId:level.id, bedId:service.bed_id||service.id,linkedBed:service.bed_id,
        name, label:level.name+' / '+name};
    }));
}

const taskRoomCache=new WeakMap();
const normalizeTaskName=text=>text.trim().toLowerCase().replace(/\s*[/／]\s*/g,' / ');
const taskBedKey=(floorId,bedId)=>JSON.stringify([floorId,bedId]);

function workbenchBed(floorId, bedId) {
  if (!documentMap?.version || workbenchBedsMap !== mapVersionKey(documentMap)) return undefined;
  return workbenchBeds.get(taskBedKey(floorId, bedId));
}

function taskBedAvailability(destination) {
  return !destination.linkedBed ? 'available'
    : workbenchBed(destination.floorId, destination.linkedBed)?.status || 'unknown';
}

async function refreshWorkbenchBeds(force = false) {
  if (!documentMap?.version || replay || document.hidden) return;
  const key = mapVersionKey(documentMap);
  if (!force && workbenchBedsMap === key) return;
  if (workbenchBedsRequest?.key === key) return workbenchBedsRequest.promise;
  const query = new URLSearchParams({map_id: documentMap.id, version: documentMap.version, summary: 1});
  const request = {key};
  workbenchBedsRequest = request;
  request.promise = (async () => {
    try {
      const beds = await api('/api/bed-census?' + query, undefined, {cache:'no-store'});
      if (replay || !documentMap.version || mapVersionKey(documentMap) !== key || workbenchBedsRequest !== request) return;
      const availabilityChanged = workbenchBedsMap !== key ||
        beds.some(bed=>workbenchBeds.get(taskBedKey(bed.floor_id,bed.bed_id))?.status !== bed.status);
      workbenchBeds = new Map(beds.map(bed=>[taskBedKey(bed.floor_id,bed.bed_id),bed]));
      workbenchBedsMap = key;
      if (!$('taskEditor').hidden) {
        refreshTaskSuggestions();
        const removed = taskDestinations().filter(bed=>taskBeds.has(bed.id) && taskBedAvailability(bed)==='vacant');
        if (removed.length) {
          for (const bed of removed) taskBeds.delete(bed.id);
          updateTaskBedSelection();
          taskFeedback('以下床位已变为空床，已从选择中移除：'+removed.map(bed=>bed.label).join('、'),true);
        }
      }
      if (typeof refreshBedTooltip === 'function') refreshBedTooltip();
      if (availabilityChanged && !$('savedTaskQueue').hidden) void loadTaskRecords().catch(()=>{});
    } catch {
      if (force && workbenchBedsMap !== key && !$('taskEditor').hidden) {
        taskFeedback('床位状态暂不可用，请稍后重试。',true);
      }
    } finally {
      if (workbenchBedsRequest === request) workbenchBedsRequest = null;
    }
  })();
  return request.promise;
}

function taskRoomRegions(level) {
  // Keep door openings closed in the wall raster so adjacent rooms stay separate.
  if (![level.width,level.height].every(size=>Number.isFinite(size) && size>=1 && size<=100)) return ()=>0;
  const step=.16, columns=Math.max(1,Math.ceil(level.width/step)), rows=Math.max(1,Math.ceil(level.height/step));
  const x0=-level.width/2, y0=-level.height/2, padding=step/Math.sqrt(2);
  const regions=new Int32Array(columns*rows);
  for (const wall of level.objects.filter(object=>object.kind==='wall')) {
    const angle=(wall.rotation||0)*Math.PI/180, cos=Math.cos(angle), sin=Math.sin(angle);
    const halfWidth=wall.width/2+padding, halfHeight=wall.height/2+padding;
    const dx=Math.abs(cos)*halfWidth+Math.abs(sin)*halfHeight;
    const dy=Math.abs(sin)*halfWidth+Math.abs(cos)*halfHeight;
    const right=Math.min(columns-1,Math.floor((wall.x+dx-x0)/step));
    const top=Math.min(rows-1,Math.floor((wall.y+dy-y0)/step));
    for (let row=Math.max(0,Math.floor((wall.y-dy-y0)/step));row<=top;row++) {
      for (let col=Math.max(0,Math.floor((wall.x-dx-x0)/step));col<=right;col++) {
        const x=x0+(col+.5)*step-wall.x, y=y0+(row+.5)*step-wall.y;
        if (Math.abs(x*cos+y*sin)<=halfWidth && Math.abs(-x*sin+y*cos)<=halfHeight) {
          regions[row*columns+col]=-1;
        }
      }
    }
  }
  const queue=new Int32Array(regions.length);
  let regionCount=0;
  return (x,y)=>{
    const col=Math.floor((x-x0)/step), row=Math.floor((y-y0)/step);
    if (col<0 || col>=columns || row<0 || row>=rows) return 0;
    const start=row*columns+col;
    if (regions[start]) return Math.max(0,regions[start]);
    const region=++regionCount;
    let tail=1;
    queue[0]=start;
    regions[start]=region;
    for (let head=0;head<tail;head++) {
      const index=queue[head], column=index%columns;
      for (const next of [index-columns,index+columns,column>0?index-1:-1,column<columns-1?index+1:-1]) {
        if (regions[next]!==0) continue;
        regions[next]=region;
        queue[tail++]=next;
      }
    }
    return region;
  };
}

function taskRoomsOn(level) {
  const cached=taskRoomCache.get(level);
  if (cached?.revision===compileRevision) return cached.rooms;
  const beds=level.objects.filter(object=>object.kind==='bed');
  const doors=level.objects.filter(object=>object.kind==='door');
  const regionAt=doors.length && beds.length ? taskRoomRegions(level) : ()=>0;
  const regionByBed=new Map(beds.map(bed=>[bed,regionAt(bed.x,bed.y)]));
  const rooms=doors.map((door,index)=>{
    const number=door.room_number?.trim();
    const explicit=number?beds.filter(bed=>normalizeTaskName(bed.room_name||'')===normalizeTaskName(number)):[];
    const angle=(door.rotation||0)*Math.PI/180;
    const sideRegions=[-1,1].map(side=>{
      // Probe both sides beyond the thickness of the wall.
      for (const offset of [.25,.4,.55,.7]) {
        const distance=side*(door.height/2+offset);
        const region=regionAt(door.x-distance*Math.sin(angle),door.y+distance*Math.cos(angle));
        if (region) return region;
      }
      return 0;
    });
    let roomBeds=explicit;
    if (sideRegions.every(Boolean) && sideRegions[0]!==sideRegions[1]) {
      const candidates=sideRegions.map(region=>beds.filter(bed=>regionByBed.get(bed)===region));
      const matches=explicit.length ? candidates.filter(group=>explicit.every(bed=>group.includes(bed))) :
        candidates.filter(group=>group.length);
      if (matches.length===1) {
        roomBeds=explicit.length ? matches[0].filter(bed=>explicit.includes(bed) || !bed.room_name?.trim()) : matches[0];
      }
    }
    const bedPrefixes=new Set(roomBeds.map(bed=>{
      const service=level.objects.find(object=>object.kind==='service' && object.bed_id===bed.id);
      return (service?.name||bed.name||'').match(/^(.+)[-－]\d+$/)?.[1];
    }));
    const name=number || (bedPrefixes.size===1 && [...bedPrefixes][0]) || '门 '+(index+1);
    return {id:door.id,floorId:level.id,name,label:level.name+' / '+name,beds:roomBeds};
  });
  taskRoomCache.set(level,{revision:compileRevision,rooms});
  return rooms;
}

const taskInputLabels={bed:'床位或服务点',room:'病房',floor:'楼层'};
function taskInputChoices(type) {
  if (type==='floor') return documentMap.floors.map(level=>({id:level.id,name:level.name,label:level.name}));
  if (type==='room') return documentMap.floors.flatMap(taskRoomsOn).filter(room=>room.beds.length);
  return taskDestinations();
}

function resolveTaskChoice(value,type) {
  const query=normalizeTaskName(value);
  const matches=taskInputChoices(type).filter(item=>
    [item.name,item.label,item.id].some(text=>normalizeTaskName(text)===query));
  const label=taskInputLabels[type];
  if (!matches.length) throw Error('未找到'+label+'「'+value+'」。');
  if (matches.length>1) throw Error(label+'「'+value+'」有重复。请加上楼层，或使用选择按钮。');
  return matches[0];
}

function taskFeedback(message='', warning=false) {
  const feedback=$('taskFeedback');
  feedback.textContent=message;
  feedback.classList.toggle('task-feedback-warning',warning);
}

function refreshTaskSuggestions() {
  const type=$('taskInputType').value;
  const input=$('taskBedNumber');
  input.placeholder={bed:'如 二层 / N2-1',room:'如 二层 / N2',floor:'如 二层'}[type];
  input.setAttribute('aria-label','手动输入'+taskInputLabels[type]);
  const suggestions=[...new Set(taskInputChoices(type).filter(item=>!['vacant','unknown'].includes(taskBedAvailability(item))).map(item=>item.label))];
  $('taskBedOptions').replaceChildren(...suggestions.map(label=>new Option(label,label)));
}

function refreshTaskBeds() {
  const byId=new Map(taskDestinations().map(bed=>[bed.id,bed]));
  const items=$('taskBeds');
  items.replaceChildren();
  for (const id of taskBeds) {
    const bed=byId.get(id);
    if (!bed) {taskBeds.delete(id);continue;}
    const item=document.createElement('li');
    item.dataset.serviceId=id;
    const remove=document.createElement('button');
    remove.type='button';
    remove.textContent='移除';
    remove.setAttribute('aria-label','移除 '+bed.label);
    remove.onclick=()=>{
      taskBeds.delete(id);
      updateTaskBedSelection();
    };
    item.append(bed.label,remove);
    items.append(item);
  }
}

function selectTaskBeds(ids,missing=0) {
  const destinations=taskDestinations();
  const byId=new Map(destinations.map(bed=>[bed.id,bed]));
  const key=bed=>taskBedKey(bed.floorId,bed.bedId);
  const selected=new Map(destinations.filter(bed=>taskBeds.has(bed.id)).map(bed=>[key(bed),bed]));
  const visitsByTask=groupTaskVisits(viewingCurrentRun());
  const occupied=new Map();
  for (const record of taskRecords) {
    if (record.archived) continue;
    const visits=visitsByTask.get(record.id)||[];
    const states=taskVisitStates(record,visits);
    const completed=states.length===record.beds.length*(record.count||1) && states.every(status=>status==='completed');
    if (completed) continue;
    for (const id of record.beds) {
      const bed=byId.get(id);
      if (bed && !occupied.has(key(bed))) occupied.set(key(bed),record.display_number||record.id);
    }
  }
  const seen=new Set(), duplicates=[], warnings=[];
  for (const id of ids) {
    const bed=byId.get(id);
    if (!bed || seen.has(key(bed))) continue;
    const bedKey=key(bed);
    seen.add(bedKey);
    const availability=taskBedAvailability(bed);
    if (availability==='vacant' || availability==='unknown') {
      warnings.push(bed.label+(availability==='vacant'?' 是空床，未加入任务。'
        : documentMap.version?' 的床位状态暂不可用。':' 需要先保存地图并查询床位状态。'));
    } else if (selected.has(bedKey)) {
      const existing=selected.get(bedKey);
      duplicates.push(existing.id);
      warnings.push(existing.label+' 重复选择');
    } else if (occupied.has(bedKey)) {
      warnings.push(bed.label+' 重复选择（未完成任务 '+occupied.get(bedKey)+'）');
    } else taskBeds.add(id);
  }
  if (missing) warnings.push(missing+' 个床位尚未关联床旁服务点。');
  updateTaskBedSelection();
  if (warnings.length) {
    highlightTaskBedConflicts(duplicates);
    taskFeedback(['已选 '+taskBeds.size+' 个巡检点。',...warnings].join('\n'),true);
  }
}

function selectWardBeds(beds) {
  if (!beds.length) {taskFeedback('所选范围内没有床位。',true);return;}
  const services=new Map(taskDestinations().map(bed=>[taskBedKey(bed.floorId,bed.bedId),bed.id]));
  const ids=beds.map(({floorId,bed})=>services.get(taskBedKey(floorId,bed.id))).filter(Boolean);
  selectTaskBeds(ids,beds.length-ids.length);
}

function selectTaskRoom(room) {
  selectWardBeds(room.beds.map(bed=>({floorId:room.floorId,bed})));
}

function selectTaskFloors(ids) {
  const beds=documentMap.floors.filter(level=>ids.includes(level.id))
    .flatMap(level=>level.objects.filter(object=>object.kind==='bed').map(bed=>({floorId:level.id,bed})));
  selectWardBeds(beds);
}

function highlightTaskBedConflicts(ids) {
  const conflicts=new Set(ids);
  for (const row of $('taskBeds').children) {
    row.classList.toggle('duplicate-task-bed',conflicts.has(row.dataset.serviceId));
  }
}

function updateTaskBedSelection() {
  refreshTaskBeds();
  taskFeedback('已选 '+taskBeds.size+' 个巡检点。');
  updateViewportHelp();
  draw();
}

function showTaskPanel(id, show) {
  $(id).hidden=!show;
  if (id==='taskEditor' && !show && $('taskFloorPicker').open) $('taskFloorPicker').close();
  $(id==='taskEditor'?'newTask':id+'Button').setAttribute('aria-expanded',String(show));
}

function setTaskPicking(mode) {
  taskPicking=mode;
  if (mode && (buildMode==='pan' || buildingOverview)) setBuildMode('select');
  $('pickTaskBeds').setAttribute('aria-pressed',String(mode==='bed'));
  $('pickTaskRooms').setAttribute('aria-pressed',String(mode==='room'));
  $('taskPickHint').textContent=mode==='room'?'点击画布上的病房门，将该病房的床位加入清单。':
    mode==='bed'?'点击画布上的床位或床旁服务点。':
      '可跨楼层选择。取消选择请在清单中点「移除」。';
  updateCanvasCursor();
  updateViewportHelp();
  draw();
}

function openTaskPanel(panel) {
  for (const id of ['taskEditor','savedTaskQueue']) showTaskPanel(id,id===panel);
  if (panel!=='taskEditor') setTaskPicking(false);
}
action('newTask',async()=>{
  if (replay || taskSubmitting || !documentMap) return;
  const open=$('taskEditor').hidden;
  openTaskPanel(open?'taskEditor':null);
  if (open) {
    taskRequestId ||= uid();
    refreshTaskSuggestions();
    refreshTaskBeds();
  }
  taskFeedback();
  if (open) {
    try {await Promise.all([loadTaskRecords(), refreshWorkbenchBeds(true)]);}
    catch (error) {taskFeedback(error.message);}
  }
});
action('savedTaskQueueButton',async()=>{
  const open=$('savedTaskQueue').hidden;
  openTaskPanel(open?'savedTaskQueue':null);
  renderTaskQueues(viewingCurrentRun()||!!replay);
  if (open && !replay) {
    try {await loadTaskRecords();}
    catch (error) {taskFeedback(error.message);}
  }
});
action('pickTaskBeds',()=>setTaskPicking(taskPicking==='bed'?false:'bed'));
action('pickTaskRooms',()=>setTaskPicking(taskPicking==='room'?false:'room'));
action('pickTaskFloors',()=>{
  setTaskPicking(false);
  const choices=$('taskFloorChoices');
  choices.replaceChildren();
  for (const level of documentMap.floors) {
    const label=document.createElement('label'), input=document.createElement('input');
    input.type='checkbox';
    input.value=level.id;
    label.append(input,level.name);
    choices.append(label);
  }
  $('addTaskFloors').disabled=true;
  $('taskFloorPicker').showModal();
});
$('taskFloorChoices').onchange=()=>{
  $('addTaskFloors').disabled=!$('taskFloorChoices').querySelector('input:checked');
};
$('cancelTaskFloors').onclick=()=>$('taskFloorPicker').close();
$('taskFloorForm').onsubmit=event=>{
  event.preventDefault();
  const ids=[...$('taskFloorChoices').querySelectorAll('input:checked')].map(input=>input.value);
  if (!ids.length) return;
  $('taskFloorPicker').close();
  selectTaskFloors(ids);
};
$('taskInputType').onchange=()=>{
  $('taskBedNumber').value='';
  refreshTaskSuggestions();
};
$('addTaskBed').onsubmit=event=>{
  event.preventDefault();
  try {
    const input=$('taskBedNumber');
    const type=$('taskInputType').value;
    const value=input.value.trim();
    if (!value) throw Error('请输入'+taskInputLabels[type]+'。');
    const item=resolveTaskChoice(value,type);
    if (type==='floor') selectTaskFloors([item.id]);
    else if (type==='room') selectTaskRoom(item);
    else selectTaskBeds([item.id]);
    input.value='';
  } catch(error) {taskFeedback(error.message);}
};

function readEditorTask() {
  if ($('taskBedNumber').value.trim()) throw Error('请先点「添加」将手动输入的巡检范围加入清单。');
  const beds=[...taskBeds];
  if (!beds.length) throw Error('请至少选择一个床位。');
  const count=Number($('count').value), period=Number($('period').value);
  if (!Number.isInteger(count) || count<1 || count*beds.length>1000 || !Number.isFinite(period) || period<0) {
    throw Error('每项任务最多包含 1000 个床位巡检项，发布间隔须为非负数。');
  }
  const labels=new Map(taskDestinations().map(bed=>[bed.id,bed.label]));
  return {request_id:taskRequestId,map_id:documentMap.id,version:documentMap.version,beds,bed_labels:beds.map(id=>labels.get(id)),
    notes:$('taskNotes').value,
    count,period,task:taskFields()};
}

function updateTaskActions() {
  $('saveTask').disabled=taskSubmitting||!!replay;
  $('publishSelectedTasks').hidden=!taskRecords.some(record=>record.status==='saved')||!!replay;
  $('publishSelectedTasks').disabled=taskSubmitting||!!replay||!selectedSavedTasks.size;
}

async function loadTaskRecords() {
  const mapId=documentMap.id, request=++taskQueueRequest;
  clearTimeout(taskQueueTimer);
  taskQueueTimer=undefined;
  try {
    const records=await api('/api/editor/tasks?map_id='+encodeURIComponent(mapId)+'&map_version='+(documentMap.version||0),undefined,{cache:'no-store'});
    if (replay || documentMap.id!==mapId || request!==taskQueueRequest) return;
    const previous=new Map(taskRecords.map(record=>[record.id,record.status]));
    taskRecords=records;
    const saved=new Set(records.filter(record=>record.status==='saved').map(record=>record.id));
    for (const id of selectedSavedTasks) if (!saved.has(id)) selectedSavedTasks.delete(id);
    const resolved=records.filter(record=>
      previous.get(record.id)==='publishing' && record.status!=='publishing' ||
      previous.get(record.id)==='queued' && record.status==='published');
    const rejected=resolved.filter(record=>record.error);
    if (rejected.length) taskFeedback('发布失败，任务仍保存在队列中。'+rejected[0].error);
    else if (resolved.some(record=>!record.request_id)) taskFeedback(resolved.length+' 项任务已发布。');
    renderTaskQueues(viewingCurrentRun());
    scheduleTaskQueueRefresh();
  } catch(error) {
    if (documentMap.id===mapId && request===taskQueueRequest) scheduleTaskQueueRefresh();
    throw error;
  }
}

function scheduleTaskQueueRefresh() {
  if (replay || taskQueueTimer!==undefined) return;
  const waiting=taskRecords.some(record=>record.status==='publishing' ||
    (record.status==='queued' && viewingCurrentRun() && state.started && !state.paused &&
      record.run_id!==state.run_id));
  if (waiting) taskQueueTimer=setTimeout(()=>loadTaskRecords().catch(error=>taskFeedback(error.message)),750);
}

async function publishEditorTasks(ids, mapId) {
  if (replay || documentMap.id!==mapId || !state?.map_id || !viewingCurrentRun() || pendingRun) {
    throw Error('请先保存地图并点击「准备巡查」，再发布已保存的任务。');
  }
  const result=await api('/api/editor/tasks',{action:'publish',ids,map_id:mapId,
    map_version:documentMap.version,run_id:state.run_id});
  if (documentMap.id!==mapId || replay) return;
  taskFeedback(result.submitted?'已提交，等待仿真确认。':'所选任务已发布或正在发布。');
  await loadTaskRecords();
  const selected=taskRecords.filter(record=>ids.includes(record.id));
  const rejected=selected.find(record=>record.status==='saved' && record.error);
  if (rejected) taskFeedback('发布失败，任务仍保存在队列中。'+rejected.error);
  else if (selected.length && selected.every(record=>record.status==='published')) taskFeedback('任务已发布。');
}

async function handleTaskAction(callback) {
  if (taskSubmitting || replay) return;
  taskSubmitting=true;
  updateTaskActions();
  try {await callback();}
  catch(error) {taskFeedback(error.message,!!error.conflicts?.length);}
  finally {
    taskSubmitting=false;
    updateTaskActions();
  }
}

async function saveEditorTask() {
  const record=readEditorTask();
  let saved;
  try {
    const setup=nativeTasks && documentMap.version && configuration.instances.some(i=>i.enabled!==false)
      ? {version:documentMap.version,models:configuration.models,instances:configuration.instances} : undefined;
    saved=await api('/api/editor/tasks',{action:'save',record,setup});
  } catch (error) {
    if (taskRequestId===record.request_id && error.conflicts) {
      highlightTaskBedConflicts(error.conflicts.map(item=>item.bed_id));
    }
    throw error;
  }
  if (replay || documentMap.id!==record.map_id) return;
  if (taskRequestId===record.request_id) {
    taskRequestId=null;
    $('taskNotes').value='';
    taskBeds.clear();
    refreshTaskBeds();
    openTaskPanel('savedTaskQueue');
  }
  taskRecords=[...taskRecords.filter(item=>item.id!==saved.id),saved];
  renderTaskQueues(viewingCurrentRun());
  taskFeedback('任务 '+(saved.display_number||saved.id)+' 已保存，待分配。创建时间 '+formatTaskCreation(saved.created_at)+'。');
  await loadTaskRecords();
}

$('saveTask').onclick=()=>handleTaskAction(saveEditorTask);
$('publishSelectedTasks').onclick=()=>handleTaskAction(()=>publishEditorTasks([...selectedSavedTasks],documentMap.id));

async function deleteSavedTask(record, permanent=false) {
  const number=record.display_number||record.number||record.id;
  const question=permanent || record.resumed_from ?
    '删除任务 '+number+'？该任务的巡检结果和地图标记会一并移除，删除后无法恢复。':
    record.status==='published'?'归档任务 '+number+'？归档后可在「归档管理」中查询。':
      '删除任务 '+number+' 并释放编号？';
  if (!confirm(question)) return;
  const result=await api('/api/editor/tasks',{action:permanent?'permanent_delete':'delete',id:record.id,
    map_id:record.map_id,request_id:record.request_id}).catch(error=>{
    if (permanent && error.message==='未知任务操作') {
      throw Error('当前工作台服务尚未加载删除功能，请重启服务后重试。');
    }
    throw error;
  });
  if (documentMap.id!==record.map_id || replay) return result;
  ++taskQueueRequest;
  selectedSavedTasks.delete(record.id);
  taskRecords=taskRecords.filter(task=>task.id!==record.id || task.request_id!==record.request_id);
  if (result.archived) taskRecords.push({...record,archived:true});
  else hideModelTooltip();
  renderTaskQueues(viewingCurrentRun());
  taskFeedback(result.archived?'任务 '+number+' 已归档。':
    result.deleted?(permanent?'已删除任务 '+number+'。':'已删除任务 '+number+'，编号已释放。'):
      '任务 '+number+' 已不在队列中。');
  return result;
}

const taskQueueStatus={blocked:'受阻',failed:'失败',pending:'待分配',assigned:'执行中',completed:'已完成',cancelled:'已取消',expired:'已超时'};
const eventLabels={
  run_completed:'巡查自动结束',
  obstacle_negotiated:'行人交涉让行',
  obstacle_pushed:'推车搬运移开',
  obstacle_push_aborted:'推车搬运中断',
  obstacle_unresolvable:'障碍无法处置',
  obstacle_added:'添加障碍',
  obstacle_moved:'移动障碍',
  obstacle_removed:'移除障碍',
  road_closure_changed:'管理封路变更',
  task_interrupted:'任务中断（进度保留）',
  task_resumed:'任务从断点恢复',
  escape_maneuver:'卡死后脱困退让'
};
function renderRuntimeEvents(events) {
  const beds = new Map(taskDestinations().map(bed=>[bed.id,bed.label]));
  renderVitalsEventLog($('events'),events.slice(-35),event=>{
    const label = eventLabels[event.event] || event.event;
    return [event.event_id,'步'+event.step,label,event.task_id,event.reason].filter(Boolean).join(' ');
  },id=>beds.get(id));
}
const TERMINAL_VISIT_STATES=['completed','cancelled','expired'];
function taskCanRerun(record,visits) {
  if (replay || record.archived || !record.map_id) return false;
  if (['saved','queued','publishing'].includes(record.status)) return false;
  // 当前没有进行中的巡查也能重新执行：先退回「待分配」，下次「准备巡查」时
  // 自动排进队列。以前这里要求必须先准备巡查，按钮永远是灰的。
  return !visits.some(({task})=>!TERMINAL_VISIT_STATES.includes(task.status));
}
function taskRerunHint(record,ready) {
  if (record.archived) return '已归档任务不可执行';
  if (['saved','queued','publishing'].includes(record.status)) return '任务已在队列中';
  if (!ready) return '任务还在执行中，结束后可重新执行';
  if (!matchesCurrentMapRun() || state?.ended) {
    return '当前没有进行中的巡查，点击后重新排队，准备巡查时自动执行';
  }
  return record.rerun_count?'已重新执行 '+record.rerun_count+' 次':'重新排进当前巡查队列';
}
async function rerunSavedTask(record) {
  const number=record.display_number||record.id;
  const live=matchesCurrentMapRun()&&!state?.ended;
  const question='重新执行任务 '+number+'？该任务会重新排进巡查队列，从第一床开始再执行一遍，'+
    (live?'将在当前巡查中接着执行。':'当前没有进行中的巡查，点「准备巡查」开始新一轮后自动执行。')+
    '本轮的记录仍保留在历史回放里。';
  if (!confirm(question)) return;
  const result=await api('/api/editor/tasks',{action:'rerun',id:record.id,
    map_id:record.map_id,request_id:record.request_id});
  if (documentMap.id!==record.map_id || replay) return result;
  await loadTaskRecords();
  renderTaskQueues(viewingCurrentRun());
  taskFeedback(result.pending_run
    ? '任务 '+number+' 已重新排队（'+(result.beds||0)+' 床），点「准备巡查」开始新一轮后自动执行。'
    : '任务 '+number+' 已重新排队（'+(result.beds||0)+' 床），将在当前巡查中从第一床开始执行。');
  return result;
}
function setTaskQueueCount(id,label,count) {
  const button=$(id+'Button');
  const title=label+'（'+count+' 项）';
  if (button.textContent!==title) button.textContent=title;
}

function groupTaskVisits(visible) {
  // 同一份任务「重新执行」后，新一轮的 patrol_id 是 `编号#n`。队列里按编号
  // 归档，但同一份任务只认最新一轮——否则上一轮的已完成会和这一轮的待分配
  // 混在一起，进度和状态都会算错。
  const groups=new Map(), specs=state?.task_specs||{};
  const generations=new Map();
  for (const task of visible?state?.tasks||[]:[]) {
    const spec=specs[task.task_id]||{};
    const raw=spec.patrol_id||task.task_id;
    const cut=raw.indexOf('#');
    const id=cut<0?raw:raw.slice(0,cut);
    const generation=cut<0?0:Number(raw.slice(cut+1))||0;
    const entry=generations.get(id)||{generation:-1,visits:[]};
    if (generation>entry.generation) {entry.generation=generation;entry.visits=[];}
    if (generation===entry.generation) entry.visits.push({task,spec});
    generations.set(id,entry);
  }
  for (const [id,entry] of generations) groups.set(id,entry.visits);
  return groups;
}

function taskVisitStates(record,visits) {
  return visits.length?[...Object.values(record.retained_visit_states||{}),...visits.map(({task})=>task.status)]:
    record.visit_states||[];
}

function renderTaskQueues(visible) {
  const saved=replay?[]:taskRecords;
  const records=saved.filter(record=>!record.archived);
  const groups=groupTaskVisits(visible);
  const known=new Set(saved.map(record=>record.id));
  for (const [id,visits] of groups) {
    // Published queue records are authoritative. Runtime visits alone cannot recreate a deleted record.
    const editorId=/^(PATROL-\d{8}-\d{4,}|TASK-[a-f0-9]{32})$/.test(id);
    if (!known.has(id) && (replay || !editorId)) {
      const task=visits[0].spec;
      records.push({id,status:'published',task,display_number:task.display_number});
    }
  }
  setTaskQueueCount('savedTaskQueue','任务队列',records.length);
  if (!$('savedTaskQueue').hidden) renderSavedTasks(records,groups);
}

function renderSavedTasks(records,groups) {
  const rows=$('savedTaskRows');
  const statuses={saved:'未发布',queued:'待分配',publishing:'发布中',published:'已发布'};
  const labelsById=new Map(taskDestinations().map(bed=>[bed.id,bed.label]));
  const reasons=state?.wait_reasons||{};
  const waiting=viewingCurrentRun() && state.started
    ? (state.paused?'巡查已暂停':'等待调度检查') : '等待启动巡查';
  const key=JSON.stringify([state?.run_id,!!replay,waiting,records,[...labelsById],[...groups],reasons]);
  if (rows.dataset.renderKey===key) return;
  const opened=new Set([...rows.querySelectorAll('details[open]')].map(item=>item.dataset.task));
  rows.dataset.renderKey=key;
  rows.replaceChildren();
  if (!records.length) rows.textContent='暂无保存的任务。';
  for (const record of records) {
    const row=document.createElement('div');
    const detail=document.createElement('details');
    detail.dataset.task=record.id;
    detail.open=opened.has(record.id);
    const summary=document.createElement('summary');
    const displayNumber=record.display_number||record.id;
    const visits=groups.get(record.id)||[];
    const visitStates=taskVisitStates(record,visits);
    const total=(record.beds?.length||0)*(record.count||1)||visitStates.length;
    const done=visitStates.filter(status=>status==='completed').length;
    const ended=total>0 && visitStates.length===total &&
      visitStates.every(value=>['completed','cancelled','expired'].includes(value));
    let status=record.request_id && record.status!=='published'?'待分配':statuses[record.status];
    if (record.completed || (total && done===total)) status='已完成';
    else if (visitStates.includes('blocked')) status='受阻';
    else if (visitStates.includes('assigned')) status='执行中';
    else if (visitStates.includes('pending')) status='待分配';
    else if (ended && visitStates.every(value=>value==='cancelled')) status='已取消';
    else if (ended && visitStates.every(value=>value==='expired')) status='已超时';
    else if (ended) status='已结束（部分床位未完成）';
    if (record.bed_conflicts?.length && !visits.length) status+=' · 床位冲突';
    if (record.vacant_beds?.length && !visits.length) status+=' · 等待床位登记';
    const progress=done+' / '+total;
    summary.textContent=[displayNumber,record.task.content||'巡查',status,progress].join(' · ');
    if (record.status==='saved' && !replay) {
      const label=document.createElement('label');
      const checkbox=document.createElement('input');
      checkbox.type='checkbox';
      checkbox.checked=selectedSavedTasks.has(record.id);
      checkbox.onchange=()=>{
        if (checkbox.checked) selectedSavedTasks.add(record.id);
        else selectedSavedTasks.delete(record.id);
        updateTaskActions();
      };
      label.append(checkbox,' 选择发布');
      checkbox.setAttribute('aria-label','选择发布 '+displayNumber);
      row.append(label);
    }
    detail.append(summary);
    if(record.resumed_from && !replay) {
      const remaining=total-Object.keys(record.retained_visit_states||{}).length;
      const retained=Object.values(record.retained_visit_states||{}).filter(v=>v==='completed').length;
      const text=record.status==='queued'?'启动新巡查后续检 '+remaining+' 个巡检项':'已接续巡查';
      detail.append(workspaceElement('p','muted','上次完成 '+retained+' 项 · '+text));
      if(record.status==='queued')summary.textContent+=' · 待续检';
      for(const [index,run] of (record.previous_runs||[record.resumed_from]).entries()){
        const back=workspaceElement('button','','回看中断前记录 '+(index+1));
        back.onclick=()=>openArchivedTaskRun(run).catch(error=>notice(error.message));
        detail.append(back);
      }
    }
    appendTaskRecordDetails(detail,record,{displayNumber,status,progress,showBeds:!visits.length,waiting});
    if (visits.length) appendTaskVisitDetails(detail,visits,labelsById,reasons,waiting);
    if (!replay && record.map_id) {
      const remove=document.createElement('button');
      remove.type='button';
      const actionLabel=record.status==='published'?'归档任务':'删除任务';
      remove.textContent=actionLabel;
      remove.setAttribute('aria-label',actionLabel+' '+displayNumber);
      remove.disabled=!['saved','queued'].includes(record.status) && !(record.status==='published' && ended);
      remove.onclick=()=>handleTaskAction(()=>deleteSavedTask(record));
      const actions=document.createElement('div');
      actions.className='bar';
      if (!nativeTasks && record.status==='published' && record.task?.content!=='异常复检') {
        const again=workspaceElement('button','','重新执行');
        again.type='button';
        again.disabled=!taskCanRerun(record,visits);
        again.title=taskRerunHint(record,!again.disabled);
        again.onclick=()=>handleTaskAction(()=>rerunSavedTask(record));
        actions.append(again);
      } else if (record.status==='published' && (record.completed || (total && done===total)) && !record.archived && record.task?.content!=='异常复检') {
        const again=workspaceElement('button','','重新执行');
        again.type='button';
        again.onclick=()=>handleTaskAction(async()=>{
          const saved=await api('/api/editor/tasks',{action:'rerun',map_id:record.map_id,
            id:record.id,version:documentMap.version,request_id:uid()});
          await loadTaskRecords();
          taskFeedback('已创建待分配任务 '+(saved.display_number||saved.id)+'，原记录已保留。');
        });
        actions.append(again);
      }
      actions.append(remove);
      if (record.status==='published' && ended) {
        const permanentDelete=document.createElement('button');
        permanentDelete.type='button';
        permanentDelete.className='delete-task';
        permanentDelete.textContent='删除任务';
        permanentDelete.setAttribute('aria-label','删除任务 '+displayNumber);
        permanentDelete.onclick=()=>handleTaskAction(()=>deleteSavedTask(record,true));
        actions.append(permanentDelete);
      }
      detail.append(actions);
      if (remove.disabled) {
        const hint=document.createElement('p');
        hint.className='muted';
        hint.textContent='任务结束后可从队列移除。';
        detail.append(hint);
      }
    }
    row.append(detail);
    rows.append(row);
  }
  updateTaskActions();
}

function formatTaskCreation(timestamp) {
  return timestamp?new Date(timestamp).toLocaleString():'';
}

function appendTaskRecordDetails(parent,record,{displayNumber,status,progress,showBeds,waiting}) {
  const metadata=document.createElement('dl');
  metadata.className='task-detail-fields';
  const fields=[['任务编号',displayNumber],['优先级',taskPriorityLabels[taskPriorityLevel(record.task.priority)]],
    ['截止时间',record.task.deadline==null?'未设置':record.task.deadline+' 仿真秒'],
    [replay?'本次运行状态':'整单状态',status],[replay?'本次完成床位数':'完成床位数',progress]];
  if (record.created_at) fields.push(['创建时间',formatTaskCreation(record.created_at)]);
  for (const [label,value] of fields) {
    const title=document.createElement('dt'), text=document.createElement('dd');
    title.textContent=label;
    text.textContent=value;
    metadata.append(title,text);
  }
  parent.append(metadata);
  if (record.notes) {
    const notes=document.createElement('p');
    notes.textContent='备注 '+record.notes;
    notes.style.whiteSpace='pre-wrap';
    parent.append(notes);
  }
  const items=document.createElement('ul');
  items.className='task-list';
  const vacant=new Set((record.vacant_beds||[]).map(item=>item.bed_id));
  const conflicts=new Map((record.bed_conflicts||[]).map(item=>[item.bed_id,item.task_number]));
  for (const [index,label] of (record.bed_labels||[]).entries()) {
    const retained=Object.entries(record.retained_visit_states||{}).filter(([key])=>Number(key)%record.beds.length===index);
    if(!showBeds && !retained.length)continue;
    const item=document.createElement('li');
    const owner=conflicts.get(record.beds[index]);
    const reason=vacant.has(record.beds[index])?'空床，等待登记':owner?'重复选择（未完成任务 '+owner+'）':
      status.startsWith('待分配')?(record.error||waiting):'';
    const prior=retained.map(([,value])=>taskQueueStatus[value]||value).join('、');
    const rest=retained.length<(record.count||1)?reason:'';
    item.textContent=[label,prior?'上次巡查'+prior:'',rest].filter(Boolean).join(' · ');
    if (owner) item.classList.add('duplicate-task-bed');
    items.append(item);
  }
  if (items.childElementCount) parent.append(items);
  if (record.error) {
    const error=document.createElement('p');
    error.textContent=record.error;
    parent.append(error);
  }
}

function appendTaskVisitDetails(detail,visits,labelsById,reasons,waiting) {
  const items=document.createElement('ul');
  items.className='task-list';
  for (const {task,spec} of visits) {
    const item=document.createElement('li');
    const title=document.createElement('strong');
    title.textContent=labelsById.get(task.bed_id)||task.bed_id;
    const info=document.createElement('p');
    const reason=task.reason||reasons[task.task_id]||(task.status==='pending'?waiting:'');
    const planned=task.status==='pending'?state?.dispatch_plan?.[task.task_id]:null;
    info.textContent=[task.robot_id||(planned?'预排 '+planned.robot_id+' · 队列第 '+planned.sequence+' 床':'未分配车辆'),
      taskQueueStatus[task.status]||task.status,
      planned?'预计仿真第 '+planned.estimated_finish+' 秒完成（含服务时间估计）':'',
      planned?.elevator_rides!=null?(planned.elevator_rides?'预计乘梯 '+planned.elevator_rides+' 次':'同层执行，无需乘梯'):'',
      planned?.elevator_wait_budget?'等梯预算 '+Math.round(planned.elevator_wait_budget)+' 秒':'',
      planned?.group_id?'床位组 '+planned.group_id:'',
      planned?.deadline_risk?'预计超过截止时间':'',reason].filter(Boolean).join(' · ');
    item.append(title,info);
    if (!replay && !nativeTasks && task.status!=='completed') {
      const buttons=document.createElement('div');
      buttons.className='bar';
      const actions=[['取消','cancel_task'],['重试','retry_task']];
      if (spec.service==='manual' && task.status==='assigned') actions.unshift(['确认','confirm_service']);
      for (const [label,action] of actions) {
        const button=document.createElement('button');
        button.type='button';
        button.textContent=label;
        button.onclick=()=>command({action,task_id:task.task_id}).catch(error=>taskFeedback(error.message));
        buttons.append(button);
      }
      item.append(buttons);
    }
    items.append(item);
  }
  detail.append(items);
}

function matchesCurrentMapRun() {
  return !!state && !!documentMap?.version &&
    (state.map_id||'corridor')===documentMap.id && (state.map_version||1)===documentMap.version;
}
function viewingCurrentRun() {
  return matchesCurrentMapRun() && !state.ended;
}
function editorRunStatus() {
  if (replay) return '巡查回放 · '+mapDisplayName(documentMap)+' · 仿真时间 '+Math.floor(state?.elapsed||0)+' 秒';
  if (!documentMap.version) return '正在编辑地图。保存新版本后可准备巡查。';
  if (matchesCurrentMapRun() && state.ended) return '巡查已结束 · 已运行 '+Math.floor(state.elapsed)+' 秒 · 可在历史回放中查看';
  if (pendingEndRun && pendingEndRun.runId===state?.run_id) return '正在结束巡查并保存记录…';
  if (!viewingCurrentRun() || !state.started) {
    return state?.map_id && viewingCurrentRun()
      ? '已准备巡查。请在运行监控中点击「启动巡查」，队列会自动下发。'
      : '地图已保存。需要仿真时，点「准备巡查」。';
  }
  const planning=state.planning;
  const planText=planning?.status==='planning'?' · 正在预排剩余床位（已排 '+planning.planned+' 床）':
    planning?.status==='ready' && planning.planned?' · 已预排 '+planning.planned+' 床 · 计算 '+planning.computation_ms+' ms · 虚线为预排路线':'';
  return (state.paused?'巡查已暂停':'巡查进行中')+' · 已运行 '+Math.floor(state.elapsed)+' 秒'+planText;
}
const elevatorModes={enabled:'可用',out_of_service:'停用',fault:'故障'};
const elevatorPhases={idle:'停靠',moving:'运行中',repositioning:'空梯接车',permission:'已放行',boarding:'等待同乘',riding:'载客运行',at_exit:'等待出梯',exiting:'车辆正在出梯'};
function updateElevatorExitOptions() {
  const lift=state?.elevators?.find(item=>item.id===$('runningElevator').value);
  const choice=$('runningElevatorExit');
  const selected=choice.value;
  options('runningElevatorExit',(lift?.service_floor_ids||[]).map(id=>[id,documentMap.floors.find(f=>f.id===id)?.name||id]));
  if (lift?.service_floor_ids.includes(selected)) choice.value=selected;
}
$('runningElevator').onchange=updateElevatorExitOptions;
function renderElevatorMonitor(visible) {
  const lifts=visible?state?.elevators||[]:[];
  $('elevatorMonitor').hidden=!lifts.length;
  if (!lifts.length) return;
  const floorName=id=>documentMap.floors.find(f=>f.id===id)?.name||id;
  const status=lifts.map(lift=>{
    const location=lift.floor_id?floorName(lift.floor_id):
      floorName(lift.origin_floor_id)+' → '+floorName(lift.destination_floor_id)+'（'+Math.round((lift.progress||0)*100)+'%）';
    const waits=Object.entries(state.elevator_wait_risk?.[lift.id]||{}).map(([floor,risk])=>
      floorName(floor)+' 等梯预算 '+Math.round(risk.budget_seconds)+' 秒（'+
      (risk.source==='observed_quantile'?'历史分位数，'+risk.samples+' 次观测':'配置区间，观测不足')+'）').join('，');
    const riders=lift.occupant_robot_ids || (lift.occupant_robot_id ? [lift.occupant_robot_id] : []);
    return [lift.name||lift.id,location,elevatorModes[lift.mode],elevatorPhases[lift.phase],waits,
      lift.external_busy_until>state.elapsed?'共享占用剩余 '+Math.ceil(lift.external_busy_until-state.elapsed)+' 秒':'',
      lift.service_direction===1?'上行批次':lift.service_direction===-1?'下行批次':'',
      riders.length?'乘车 '+riders.join('、'):'',
      lift.passenger_id?'乘梯 '+lift.passenger_id:'',
      lift.waiting_robot_ids.length?'候梯 '+lift.waiting_robot_ids.join('、'):'',
      lift.blocked_exit_floors.length?'出口堵塞 '+lift.blocked_exit_floors.map(floorName).join('、'):''].filter(Boolean).join(' · ');
  }).join('\n');
  if ($('elevatorStatus').textContent!==status) $('elevatorStatus').textContent=status;
  $('elevatorControls').hidden=!!replay || state.engine==='zhongyi';
  const debug=$('elevatorControls').closest('details');
  if (debug) debug.hidden=state.engine==='zhongyi';
  const picker=$('runningElevator');
  const ids=lifts.map(item=>item.id);
  const key=JSON.stringify([state.run_id,ids]);
  if (picker.dataset.lifts!==key) {
    const selected=picker.value;
    options('runningElevator',lifts.map(lift=>[lift.id,lift.name||lift.id]),ids.includes(selected)?selected:ids[0]);
    picker.dataset.lifts=key;
    updateElevatorExitOptions();
  }
  $('elevatorTimeline').hidden=state.engine==='zhongyi';
  $('elevatorTimeline').href='/api/run-elevators?run_id='+encodeURIComponent(state.run_id);
}
for (const [id,mode] of [['enableElevator','enabled'],['disableElevator','out_of_service'],['faultElevator','fault']]) {
  action(id,()=>command({action:'set_elevator_state',run_id:state.run_id,elevator_id:$('runningElevator').value,mode}));
}
for (const [id,blocked] of [['blockElevatorExit',true],['freeElevatorExit',false]]) {
  action(id,()=>command({action:'set_elevator_exit_blocked',run_id:state.run_id,
    elevator_id:$('runningElevator').value,floor_id:$('runningElevatorExit').value,blocked}));
}
for (const [id,clear] of [['simulateElevatorTraffic',false],['clearElevatorTraffic',true]]) {
  action(id,()=>command({action:'set_elevator_traffic',run_id:state.run_id,elevator_id:$('runningElevator').value,
    busy_for:clear?0:Number($('elevatorTrafficSeconds').value)}));
}
let pendingPolicyCommand=null;
action('applyDispatchPolicy',async()=>{
  if (replay || !viewingCurrentRun()) throw Error('请先准备当前地图的巡查运行');
  const policy={};
  for (const input of $('dispatchPolicyPanel').querySelectorAll('[data-policy-key]')) {
    if (input.value==='' || !input.checkValidity()) throw Error('请填写有效的调度参数');
    policy[input.dataset.policyKey]=Number(input.value);
  }
  const result=await command({action:'set_dispatch_policy',run_id:state.run_id,policy});
  pendingPolicyCommand={id:result.command_id,run_id:state.run_id};
  $('dispatchPolicyFeedback').textContent='已提交，等待运行器复核。';
});
const policyNames={baseline:'常规',previous:'原联合',dispatch:'派车',local:'避障',team:'协同',combined:'联合',
  fixed_rules:'规则＋固定',batch_only:'仅批次',rules:'纯规则',constant:'固定方案',batch:'批次调度'};
$('deepMode').onchange=()=>{$('lightSwitches').hidden=!!$('deepMode').value;};
$('trainingResults').ontoggle=async()=>{
  if(!$('trainingResults').open)return;
  try {
    const {history,comparison,selected,pretraining,constant}=await api('/api/learning/report');
    if(!history?.length)throw Error('没有已评估的深度模型');
    const values=history.map(r=>r.reward), lo=Math.min(...values), hi=Math.max(...values);
    $('trainingSummary').textContent=(pretraining?pretraining+' 轮预训练 + ':'')+
      history.reduce((s,r)=>s+r.episodes,0)+' 轮训练 · '+history.length+' 批 · '+
      (selected?'验证选用第 '+selected+' 批':'末批平均回报 '+values.at(-1).toFixed(2))+
      (constant?' · 验证集平均回报（越高越好） · 固定方案为'+constant:'');
    const ctx=$('rewardChart').getContext('2d');
    ctx.clearRect(0,0,600,210);
    ctx.font='20px sans-serif';ctx.fillStyle='#536e68';ctx.lineWidth=1;
    for(let i=0;i<=2;i++){
      const y=24+i*74;
      ctx.fillText((hi-(hi-lo)*i/2).toFixed(1),4,y+6);
      ctx.strokeStyle='#d6e6df';ctx.beginPath();ctx.moveTo(76,y);ctx.lineTo(590,y);ctx.stroke();
    }
    ctx.beginPath();ctx.strokeStyle='#116e5b';ctx.lineWidth=4;
    values.forEach((v,i)=>ctx.lineTo(76+510*i/Math.max(1,values.length-1),24+148*(hi-v)/(hi-lo||1)));
    ctx.stroke();ctx.fillText('第 1 批',76,204);ctx.fillText('第 '+history.length+' 批',482,204);
    $('stressSelector').hidden=$('demoSelector').hidden=!comparison.previous;
    $('stressSuite').onchange=()=>{
      const suite=$('stressSuite').value;
      $('demoNote').textContent=comparison.previous?
        (suite?'回放所选场景的首轮。':'默认回放四车混行。')+' 紫色为行人，切换策略可对照同一场景。':'';
      $('policyRows').replaceChildren();
      for(const [id,all] of Object.entries(comparison)){
        const runs=all.filter(run=>!suite||run.suite===suite);
        if(!runs.length)continue;
        const row=$('policyRows').insertRow();
        const sum=k=>runs.reduce((s,r)=>s+r[k],0);
        for(const value of [policyNames[id],sum('completed')+'/'+(6*runs.length),(sum('ticks')/4/runs.length).toFixed(1),(sum('waits')/4/runs.length).toFixed(1),sum('blocked')])
          row.insertCell().textContent=value;
      }
    };
    $('stressSuite').onchange();
  } catch(e){$('trainingSummary').textContent=e.message;}
};
action('demoReplay',async()=>{
  await switchWorkspace('replay');
  if(workspaceView!=='replay')return;
  await loadWorkspaceReplay('training-demo');
  if(replay?.id==='training-demo'&&workspaceView==='replay'){
    setBuildingOverview(true);
    $('playFrames').click();
  }
});
action('applyLearning',async()=>{
  if(replay || !viewingCurrentRun() || !state.learning) throw Error('当前巡查不可用');
  const heads=$('deepMode').value.split(',').filter(Boolean);
  const result=await command({action:'set_learning',run_id:state.run_id,
    heads,dispatch:!heads.length&&$('learnDispatch').checked,avoidance:!heads.length&&$('learnAvoidance').checked});
  $('learningPanel').dataset.pending=result.command_id;
  $('learningFeedback').textContent='正在应用策略…';
});
function renderLearning(settings) {
  const panel=$('learningPanel');
  panel.hidden=!settings;
  if(!settings)return;
  const heads=settings.heads||[];
  const stamp=JSON.stringify([state.run_id,!!settings.dispatch,!!settings.avoidance,heads]);
  if(panel.dataset.stamp!==stamp){
    $('learningFeedback').textContent='';
    panel.dataset.stamp=stamp;
    $('deepMode').value=heads.join(',');
    $('deepMode').onchange();
    $('learnDispatch').checked=!!settings.dispatch;
    $('learnAvoidance').checked=!!settings.avoidance;
  }
  for(const key of ['dispatch','avoidance']){
    const label=settings[key]?'已开启':'已关闭';
    const detail=settings[key+'_last']|| (key==='dispatch'?'仅在多辆车可接单时选择':'遇车或推车阻挡时选择');
    $(key+'Decisions').textContent=label+' · '+(settings[key+'_count']||0)+' 次决策 · '+detail;
  }
  const decisions=heads.length===3 && settings.stats?.batch ? ['batch',...heads] : heads;
  $('deepDecisions').textContent=decisions.map(h=>{
    const stat=settings.stats?.[h];
    return policyNames[h]+' '+(stat?.count||0)+' 次'+(stat?' · '+stat.last:'');
  }).join(' / ');
  for(const id of ['learnDispatch','learnAvoidance']) $(id).disabled=!settings.available||state.ended;
  $('deepMode').disabled=!settings.deep_available||state.ended;
  $('trainingResults').hidden=!settings.deep_available;
  $('applyLearning').disabled=state.ended;
  if(panel.dataset.pending){
    const event=state.events?.find(e=>e.command_id===panel.dataset.pending);
    if(event){
      $('learningFeedback').textContent=event.event==='command_applied'?'已应用到本次巡查。':event.reason;
      delete panel.dataset.pending;
    }
  }
}
function renderDispatchPolicy(current) {
  const panel=$('dispatchPolicyPanel');
  const prepared=current && !replay && !!state?.map_id;
  const policy=prepared?state.dispatch_policy:null;
  const hint=$('dispatchPolicyUnavailable');
  $('dispatchPolicyForm').hidden=!policy;
  renderLearning(prepared?state.learning:null);
  hint.hidden=!!policy||!!(prepared&&state.learning);
  if (!policy) {
    let message='请先在「车队配置」中点击「准备当前地图」。准备完成后即可调整调度偏好。';
    if (prepared) message='当前运行未提供调度参数。请确认服务版本后重新准备巡查。';
    else if (!documentMap?.version) message='请先保存地图，再到「车队配置」中点击「准备当前地图」。';
    if (hint.textContent!==message) hint.textContent=message;
    return;
  }
  const stamp=state.run_id+JSON.stringify(policy);
  if (panel.dataset.policy!==stamp && !panel.contains(document.activeElement)) {
    for (const input of panel.querySelectorAll('[data-policy-key]')) input.value=policy[input.dataset.policyKey];
    panel.dataset.policy=stamp;
  }
  $('applyDispatchPolicy').disabled=!!replay;
  for (const input of panel.querySelectorAll('[data-policy-key]')) input.disabled=!!replay;
  if (pendingPolicyCommand?.run_id===state.run_id) {
    const event=state.events?.findLast(item=>item.command_id===pendingPolicyCommand.id &&
      ['command_applied','command_rejected'].includes(item.event));
    if (event) {
      $('dispatchPolicyFeedback').textContent=event.event==='command_applied'?'已应用到当前运行。':event.reason;
      pendingPolicyCommand=null;
    }
  }
}
function renderPassageMonitor(visible) {
  const passages=visible?state?.passages||[]:[];
  $('passageMonitor').hidden=!passages.length;
  if (!passages.length) return;
  const text=passages.map(item=>{
    const floorName=documentMap.floors.find(f=>f.id===item.floor_id)?.name||item.floor_id;
    return [floorName+' / '+item.name,item.exit_blocked?'出口堵塞':'出口可用',
      item.occupant_robot_id?'占用 '+item.occupant_robot_id:'空闲',
      item.waiting_robot_ids.length?'等待 '+item.waiting_robot_ids.join('、'):''].filter(Boolean).join(' · ');
  }).join('\n');
  if ($('passageStatus').textContent!==text) $('passageStatus').textContent=text;
  $('passageControls').hidden=!!replay;
  const picker=$('runningPassage');
  const key=JSON.stringify([state.run_id,passages.map(item=>item.id)]);
  if (picker.dataset.passages!==key) {
    options('runningPassage',passages.map(item=>[item.id,item.name]),
      passages.some(item=>item.id===picker.value)?picker.value:passages[0].id);
    picker.dataset.passages=key;
  }
}
for (const [id,blocked] of [['blockPassageExit',true],['freePassageExit',false]]) {
  action(id,()=>command({action:'set_passage_exit_blocked',run_id:state.run_id,
    passage_id:$('runningPassage').value,blocked}));
}
function robotPerceptionView() {
  return (typeof workspaceAllowsPerceptionView!=='function'||workspaceAllowsPerceptionView()) && !$('perceptionMonitor').hidden && $('perceptionView').value==='robot';
}

function updatePerceptionSelection() {
  if (robotPerceptionView()) {
    const robot=state?.robots?.find(item=>item.id===$('perceptionRobot').value);
    if (robot?.floor_id && robot.floor_id!==floor().id) {
      $('floor').value=robot.floor_id;
      $('floor').onchange();
    }
  }
  renderState();
}
$('perceptionView').onchange=updatePerceptionSelection;
$('perceptionRobot').onchange=updatePerceptionSelection;

function pickObstaclePosition(point) {
  $('sceneObstacleX').value=point[0].toFixed(2);
  $('sceneObstacleY').value=point[1].toFixed(2);
  pickingObstaclePosition=false;
  $('pickObstaclePosition').setAttribute('aria-pressed','false');
  $('sceneObstacleResult').textContent='已选 '+floor().name+' 的位置。';
}
action('pickObstaclePosition',()=>{
  pickingObstaclePosition=!pickingObstaclePosition;
  $('pickObstaclePosition').setAttribute('aria-pressed',String(pickingObstaclePosition));
  $('sceneObstacleResult').textContent=pickingObstaclePosition?'请在当前楼层画布点击位置。':'';
});
$('sceneObstacleKind').onchange=()=>{
  const kind=$('sceneObstacleKind').value;
  $('sceneExtra').hidden=kind==='cart'||state?.engine==='zhongyi';
  if (state?.engine==='zhongyi') {
    $('saveSceneObstacle').textContent=kind==='person'?'添加行人':'添加或移动';
  }
  $('sceneExtraXLabel').textContent=kind==='person'?'终点 X（可选）':'封路宽（米）';
  $('sceneExtraYLabel').textContent=kind==='person'?'终点 Y（留空=自主走动）':'封路深（米）';
  if (!sceneEditingId) {
    const input=$('sceneObstacleId'), value=input.value.trim();
    // 新编号跟着类型换前缀（cart-1 → person-1），手输的编号不覆盖
    if (!value || /^(cart|person|closure)-\d+$/.test(value)) input.value=nextSceneObstacleId(kind);
  }
  updateSceneObstacleHint();
};

// ------------------------------------------------------------ 障碍编号：新建 / 选择
// 已经设置好的障碍、封路都挂在编号上。"选择已有编号"就是把这个编号当前的参数
// 填回表单（改位置、改类型、删掉）；"新建编号"则清空表单并给一个没被占用的
// 默认编号，避免手输一串一样的字符。
const sceneKindLabels={cart:'小推车',person:'行人',closure:'管理封路'};
let sceneEditingId=null;

function sceneObstacleEntries() {
  const entries=[];
  for (const item of state?.dynamic_obstacles||[]) {
    entries.push({id:item.id,kind:item.kind,floor_id:item.floor_id,xy:item.xy,size:item.size});
  }
  for (const item of state?.road_closures||[]) {
    entries.push({id:item.id,kind:'closure',floor_id:item.floor_id,xy:[item.x,item.y],
      size:[item.width,item.height]});
  }
  return entries;
}

function findSceneObstacle(id) {
  return sceneObstacleEntries().find(item=>item.id===id)||null;
}

function nextSceneObstacleId(kind) {
  const used=new Set(sceneObstacleEntries().map(item=>item.id));
  const prefix=kind==='person'?'person':kind==='closure'?'closure':'cart';
  let index=1;
  while (used.has(prefix+'-'+index)) index+=1;
  return prefix+'-'+index;
}

function renderSceneObstaclePick() {
  const pick=$('sceneObstaclePick');
  if (!pick) return;
  const entries=sceneObstacleEntries();
  // 只按"编号/类型/楼层"变化重建下拉：行人会一直走动，xy 每帧都在变，
  // 把它放进 key 会让下拉框每帧重建，用户根本选不动。
  const key=JSON.stringify([$('sceneObstacleId').value.trim(),sceneEditingId,
    entries.map(item=>[item.id,item.kind,item.floor_id])]);
  if (pick.dataset.entries===key) return;
  pick.dataset.entries=key;
  const current=$('sceneObstacleId').value.trim();
  const rows=[['','＋ 新建编号']];
  for (const item of entries.slice().sort((a,b)=>a.id.localeCompare(b.id))) {
    const floorName=documentMap?.floors?.find(floor=>floor.id===item.floor_id)?.name||item.floor_id;
    rows.push([item.id,item.id+'（'+(sceneKindLabels[item.kind]||item.kind)+' · '+floorName+'）']);
  }
  if (current && !entries.some(item=>item.id===current)) rows.push([current,'（未保存）'+current]);
  options('sceneObstaclePick',rows);
  pick.value=current&&entries.some(item=>item.id===current)?current:'';
}

function loadSceneObstacle(id) {
  const input=$('sceneObstacleId');
  const item=id?findSceneObstacle(id):null;
  input.value=id||'';
  if (!item) {
    sceneEditingId=null;
    const kind=$('sceneObstacleKind').value;
    input.value=nextSceneObstacleId(kind);
    $('sceneExtraX').value='';
    $('sceneExtraY').value='';
    updateSceneObstacleHint();
    renderSceneObstaclePick();
    return;
  }
  sceneEditingId=item.id;
  $('sceneObstacleKind').value=item.kind;
  $('sceneObstacleKind').onchange();
  if (item.floor_id && item.floor_id!==floor().id) {
    $('floor').value=item.floor_id;
    $('floor').onchange();
  }
  $('sceneObstacleX').value=Number(item.xy[0]).toFixed(2);
  $('sceneObstacleY').value=Number(item.xy[1]).toFixed(2);
  if (item.kind==='closure') {
    $('sceneExtraX').value=Number(item.size[0]).toFixed(2);
    $('sceneExtraY').value=Number(item.size[1]).toFixed(2);
  } else {
    $('sceneExtraX').value='';
    $('sceneExtraY').value='';
  }
  updateSceneObstacleHint();
  renderSceneObstaclePick();
}

function updateSceneObstacleHint() {
  const hint=$('sceneObstacleHint');
  if (!hint) return;
  const kind=$('sceneObstacleKind').value;
  const id=$('sceneObstacleId').value.trim();
  const exists=!!findSceneObstacle(id);
  if (nativeTasks) {
    hint.textContent=kind==='person'?'选择起点后添加随机行走人员。':'选取已有推车可更新位置或移除。';
    return;
  }
  hint.textContent=[
    exists?'编号 '+id+' 已存在：保存会更新它的位置与参数，点「移除」可清掉。':
      (id?'编号 '+id+' 是新编号：保存后出现在场景里，车辆扫描到才会发现。':''),
    kind==='cart'?'小推车：可移动物体，没有自主移动能力，机器人会把它推到旁边。':
      kind==='person'?'行人：可交涉对象，只给初始位置就会自己走动，遇到车会自己让开。':
        '管理封路：固定静态障碍，搬不动也谈不动，只能等解除后恢复通行。'
  ].filter(Boolean).join(' ');
}

$('sceneObstaclePick').onchange=()=>{
  loadSceneObstacle($('sceneObstaclePick').value);
  $('sceneObstacleResult').textContent='';
  $('sceneObstacleId').focus();
};
action('newSceneObstacleId',()=>{
  loadSceneObstacle(null);
  $('sceneObstacleResult').textContent='已切换到新编号，填好位置后点「添加或移动」即可加入场景。';
  $('sceneObstacleX').focus();
});
$('sceneObstacleId').oninput=()=>{
  sceneEditingId=findSceneObstacle($('sceneObstacleId').value.trim())?$('sceneObstacleId').value.trim():null;
  updateSceneObstacleHint();
  renderSceneObstaclePick();
};

function sceneNumber(id) {
  const value=$(id).value.trim();
  if (!value || !Number.isFinite(Number(value))) throw Error('请填写有效的米制坐标或尺寸');
  return Number(value);
}
async function sendSceneCommand(remove) {
  if (replay || !viewingCurrentRun() || !state?.perception) throw Error('请先准备当前地图的巡查');
  const id=$('sceneObstacleId').value.trim();
  const kind=$('sceneObstacleKind').value;
  const action=kind==='closure'?(remove?'clear_road_closure':'set_road_closure'):(remove?'remove_obstacle':'upsert_obstacle');
  const input={action,id,run_id:state.run_id};
  if (!remove) {
    Object.assign(input,{kind,floor_id:floor().id,x:sceneNumber('sceneObstacleX'),y:sceneNumber('sceneObstacleY')});
    if (kind==='closure') Object.assign(input,{width:sceneNumber('sceneExtraX'),height:sceneNumber('sceneExtraY')});
    if (kind==='person' && state.engine!=='zhongyi' && ($('sceneExtraX').value || $('sceneExtraY').value)) {
      input.target=[sceneNumber('sceneExtraX'),sceneNumber('sceneExtraY')];
    }
  }
  const result=await command(input);
  pendingSceneCommand={id:result.command_id,run_id:input.run_id};
  $('sceneObstacleResult').textContent='已提交，等待仿真步生效。';
}
for (const [id,remove] of [['saveSceneObstacle',false],['removeSceneObstacle',true]]) {
  action(id,async()=>{
    try {await sendSceneCommand(remove);}
    catch(error) {$('sceneObstacleResult').textContent=error.message;}
  });
}

function selectedScanRobot() {
  if (!workspaceAllowsPerceptionView() || $('toggleScan').getAttribute('aria-pressed')!=='true') return '';
  return robotPerceptionView()?$('perceptionRobot').value:$('scanRobot').value;
}

$('toggleScan').onclick=()=>{
  const button=$('toggleScan');
  button.setAttribute('aria-pressed',String(button.getAttribute('aria-pressed')!=='true'));
  renderState();
};
$('scanRobot').onchange=()=>{
  const id=$('scanRobot').value;
  if (id==='*') $('perceptionView').value='global';
  else if (robotPerceptionView()) $('perceptionRobot').value=id;
  const robot=state?.robots?.find(item=>item.id===id);
  if (!buildingOverview && robot?.floor_id && robot.floor_id!==floor().id) {
    $('floor').value=robot.floor_id;
    $('floor').onchange();
  }
  renderState();
};

function renderScanLegend(scans) {
  const visible=scans.filter(s=>buildingOverview||s.floor_id===floor().id);
  $('scanLegend').hidden=!visible.length;
  if (!visible.length) return;
  const beams=visible.flatMap(s=>s.beams);
  const hits=beams.filter(beam=>beam.kind!=='free').length;
  const text=visible.length+' 台 · 命中 '+hits+' / '+beams.length;
  if ($('scanSummary').textContent!==text) $('scanSummary').textContent=text;
}

function renderPerceptionMonitor(visible) {
  const observations=visible?state?.perception:null;
  const ids=Object.keys(observations||{});
  const showControls=ids.length>0 && workspaceAllowsPerceptionView();
  $('scanControls').hidden=!showControls;
  $('perceptionMonitor').hidden=!ids.length;
  if (!ids.length) return;
  $('obstacleControls').hidden=!!replay;
  renderSceneObstaclePick();
  updateSceneObstacleHint();
  const pick=$('perceptionRobot');
  const key=JSON.stringify(ids);
  if (pick.dataset.robots!==key) {
    options('perceptionRobot',ids.map(id=>[id,id]),ids.includes(pick.value)?pick.value:ids[0]||'');
    pick.dataset.robots=key;
    const choice=$('scanRobot');
    options('scanRobot',[['*','全部车辆'],...ids.map(id=>[id,id])],ids.includes(choice.value)?choice.value:'*');
    choice.hidden=ids.length<2;
  }
  const local=observations[pick.value], scan=local?.scan;
  const metrics=robotPerceptionView()?null:state.perception_metrics?.[pick.value];
  const dstar=state?.dstar_metrics?.[pick.value];
  const text=[pick.value,local?.decision,
    scan?'扫描步 '+scan.step:'等待扫描',
    state.engine==='zhongyi'?'测距射线显示模拟回波':
    robotPerceptionView()?'绿格为空闲，橙格为观测到的移动障碍，其余未确认':'全景显示场景障碍与管理封路',
    metrics?.min_clearance!=null?'最小间距 '+metrics.min_clearance+' m':'',
    metrics?'接触步 '+metrics.contact_steps+' · 动态障碍拦截 '+metrics.truth_interventions+' · 多车联锁 '+(metrics.vehicle_guard_steps||0)+
      (metrics.escapes?' · 卡死脱困 '+metrics.escapes+' 次':''):'',
    metrics?'行人交涉 '+(metrics.negotiated||0)+' 次 · 推车搬运 '+(metrics.pushed||0)+' 次':'',
    dstar?'D* Lite 增量重规划 '+(dstar.replans||0)+' 次 · 本次扩展 '+(dstar.last_expanded??0)+' 节点 / '+
      Number(dstar.last_ms??0).toFixed(2)+' ms · 兜底 A* '+(dstar.fallbacks||0)+' 次':''].filter(Boolean).join(' · ');
  if ($('perceptionStatus').textContent!==text) $('perceptionStatus').textContent=text;
  if (pendingSceneCommand && pendingSceneCommand.run_id===state.run_id) {
    const event=state.events?.findLast(item=>item.command_id===pendingSceneCommand.id &&
      ['command_applied','command_rejected'].includes(item.event));
    if (event) {
      $('sceneObstacleResult').textContent=event.event==='command_rejected'?event.reason:'已在仿真步 '+event.step+' 生效。';
      pendingSceneCommand=null;
    }
  }
}

let visitorCommand=null;
function renderVisitors(locked) {
  const panel=$('liveVisitors');
  panel.hidden=locked || state?.engine!=='zhongyi' || state.ended;
  if(panel.hidden)return;
  const list=$('visitorList'), items=state.dynamic_obstacles||[];
  const level=id=>documentMap.floors.find(f=>f.id===id)?.name||'';
  const stamp=JSON.stringify([state.run_id,items.map(o=>o.id)]);
  if(list.dataset.key!==stamp){
    const old=list.value;
    list.replaceChildren(...(items.length?items.map(o=>new Option(o.id,o.id)):[new Option('暂无投放','')]));
    if(items.some(o=>o.id===old)) list.value=old;
    list.dataset.key=stamp;
  }
  items.forEach((o,i)=>{
    const text=[o.id,level(o.floor_id),o.status,o.target_floor_id?'→ '+level(o.target_floor_id):''].filter(Boolean).join(' · ');
    if(list.options[i].text!==text)list.options[i].text=text;
  });
  list.disabled=$('removeVisitor').disabled=!items.length;
  const hint=(buildingOverview?'整栋随机投放':floor().name+'内投放')+' · 行人自主选路，可乘梯换层'+
    (!state.started||state.paused?' · 运行后开始移动':'');
  if($('visitorHint').textContent!==hint)$('visitorHint').textContent=hint;
  if(panel.dataset.run!==state.run_id){
    panel.dataset.run=state.run_id;
    $('visitorResult').textContent='';
    visitorCommand=null;
  }
  if(visitorCommand){
    const event=state.events?.findLast(e=>e.command_id===visitorCommand);
    if(event){
      $('visitorResult').textContent=event.event==='command_rejected'?event.reason:'已生效';
      visitorCommand=null;
    }
  }
}
for(const [id,kind] of [['randomCart','cart'],['randomPerson','person'],['removeVisitor',null]]){
  action(id,async()=>{
    if(replay||!viewingCurrentRun()||state.ended)throw Error('请先准备当前地图');
    const request=kind?{action:'random_obstacle',kind,floor_id:buildingOverview?null:floor().id}:
      {action:'remove_obstacle',id:$('visitorList').value};
    $('visitorResult').textContent='正在提交…';
    visitorCommand=(await command({...request,run_id:state.run_id})).command_id;
  },error=>{$('visitorResult').textContent=error.message;});
}

function renderState() {
  if (!documentMap) return;
  syncIssues();
  const current = viewingCurrentRun();
  const status = $('runtime');
  const message = editorRunStatus();
  if (status.textContent!==message) status.textContent = message;
  const controlsLocked=!!replay || !current || !!pendingRun || !!pendingEndRun;
  renderVisitors(controlsLocked);
  $('pause').disabled = controlsLocked || !state?.started || !!state.paused;
  $('resume').disabled = controlsLocked || (!state?.map_id && !state?.started) || (!!state?.started && !state.paused);
  $('resume').textContent = state?.started || state?.ended ? '继续' : '启动巡查';
  $('endRun').disabled = controlsLocked || !state?.started;
  $('speed').disabled = controlsLocked;
  const drive=$('driveSpeed');
  if(drive){
    drive.closest('label').hidden=state?.engine!=='zhongyi';
    drive.disabled=controlsLocked;
    if(document.activeElement!==drive)drive.value=String(state?.drive_speed??2);
    if(document.activeElement!==$('speed'))$('speed').value=String(state?.speed??1);
  }
  const visible = current || !!replay;
  const batteryText = visible ? (state?.robots||[]).filter(robot=>typeof robot.battery_percent==='number')
    .map(robot=>robot.id+' 电量 '+robot.battery_percent+'%（最低 '+robot.safety_battery_percent+'%）').join(' · ') : '';
  const fleet=$('fleetBattery');
  if (fleet.textContent!==batteryText) fleet.textContent=batteryText;
  const coverage=visible?state?.floor_coverage:null;
  const floorName=id=>documentMap.floors.find(item=>item.id===id)?.name||id;
  const coverageText=coverage?[
    '楼层驻留：'+Object.entries(coverage.counts).map(([id,count])=>floorName(id)+' '+count+' 台').join('，'),
    coverage.ready_counts?'可接单：'+Object.entries(coverage.ready_counts).map(([id,count])=>
      floorName(id)+' '+count+' 台 / 目标 '+coverage.target_counts[id]+' 台').join('，'):'',
    coverage.vacancy_seconds?Object.entries(coverage.vacancy_seconds).filter(([,seconds])=>seconds>0)
      .map(([id,seconds])=>floorName(id)+' 服务空窗 '+Math.floor(seconds)+' 秒').join('，'):'',
    coverage.moves.length?'正在补位：'+coverage.moves.map(move=>move.robot_id+' → '+floorName(move.floor_id)).join('，'):'',
    coverage.preparing?'正在计算缺车楼层的补位路线':'',
    coverage.projected_missing_floors.length?'预计缺车楼层：'+coverage.projected_missing_floors.map(floorName).join('、'):'',
    coverage.reason||(coverage.robot_shortage?'机器人少于楼层数，至少 '+coverage.robot_shortage+' 层无法同时驻留':'')].filter(Boolean).join(' · '):'';
  if ($('floorCoverage').textContent!==coverageText) $('floorCoverage').textContent=coverageText;
  renderDispatchPolicy(current);
  renderTaskQueues(visible);
  renderElevatorMonitor(visible);
  renderPassageMonitor(visible);
  renderPerceptionMonitor(visible);
  scheduleTaskQueueRefresh();
  renderRuntimeEvents(visible && (replay || state?.started) ? state.events || [] : []);
  draw();
}
function cancelReplayLoad() {
  if(typeof stopPlayback==='function')stopPlayback();
  replayRequest++;replayLoading=false;
}
function captureReplayDraft() {
  return {liveState:typeof state==='undefined'?null:state,floor:floor().id,selected,beds:[...taskBeds],mapId:taskMapId,requestId:taskRequestId,
    notes:$('taskNotes').value,taskOpen:!$('taskEditor').hidden,queueOpen:!$('savedTaskQueue').hidden,
    inspector:[...$('inspector').querySelectorAll('input[id],select[id],textarea[id]')].map(input=>
      ({id:input.id,value:input.value,checked:input.checked}))};
}
action('loadReplay',()=>loadWorkspaceReplay($('runs').value));
async function loadWorkspaceReplay(run){
  cancelReplayLoad();
  const request=++replayRequest;replayLoading=true;
  if(typeof renderWorkbench==='function')renderWorkbench();
  try {
    const loaded=await api(run==='training-demo'?'/api/learning/replay?'+new URLSearchParams({
      suite:$('stressSuite').value||'mixed',mode:$('demoPolicy').value
    }):'/api/replay?run_id='+encodeURIComponent(run)+'&start=0');
    loaded.id=run;loaded.total??=loaded.snapshots.length;loaded.start??=0;
    if(request!==replayRequest)return;
    if(!replay){runningMap=clone(documentMap);replayDraft=captureReplayDraft();}
    replay=loaded;
    if(replay.map.floors)documentMap=clone(replay.map);
    else {
      const old=replay.map;
      documentMap={id:old.map_id||'corridor',version:old.version||1,name:'历史运行',floors:[{id:'F1',name:'一层',width:22,height:18,
        objects:[...old.boxes.map((b,i)=>({id:'old-'+i,kind:'furniture',x:b.x,y:b.y,width:b.sx,height:b.sy,rotation:0})),
          ...old.stops.map(([id,p])=>({id,kind:'service',x:p[0],y:p[1],width:.2,height:.2,rotation:0}))]}]};
    }
    $('replaySlider').max=Math.max(0,replay.total-1);$('replaySlider').value=0;selected=null;
    refresh();await compile();if(request===replayRequest)showReplay();
  } finally {
    if(request===replayRequest){replayLoading=false;if(typeof renderWorkbench==='function')renderWorkbench();}
  }
}
function showReplay() {
  if(!replay)return;
  const index=Number($('replaySlider').value);
  $('frameControls').hidden=!replay.total;
  const snapshot=replay.snapshots[index-replay.start];
  if(!snapshot?.robots){$('replayInfo').textContent='该帧没有有效记录';return;}
  state=clone(snapshot);
  state.events=replay.events.filter(e=>e.step<=state.step);
  $('replayInfo').textContent='原地图版本 '+documentMap.version+' · 快照 '+(index+1)+'/'+replay.total+
    ' · 仿真 '+Number(state.elapsed||0).toFixed(2)+' 秒';
  if(replay.id==='training-demo'){
    const people=state.dynamic_obstacles.filter(o=>o.kind==='person').length;
    $('replayInfo').textContent=policyNames[replay.mode]+'演示 · '+state.robots.length+' 车 · '+people+' 名行人 · '+$('replayInfo').textContent+' · '+
      Object.entries(state.learning.stats).map(([h,s])=>policyNames[h]+' '+s.count+' 次 · '+s.last).join(' / ');
  }
  renderState();
}
let playbackTimer,playing=false,seekRequest=0;
function stopPlayback(){
  clearTimeout(playbackTimer);playing=false;seekRequest++;
  $('playFrames').textContent='播放';
  $('frameControls').hidden=!replay;
}
async function seekFrame(target) {
  const current=replay, request=++seekRequest;
  if(!current?.total)return;
  const index=Math.max(0,Math.min(current.total-1,target));
  $('replaySlider').value=index;
  if(index<current.start || index>=current.start+current.snapshots.length) {
    $('replayInfo').textContent='正在读取快照 '+(index+1);
    try {
      const page=await api('/api/replay?run_id='+encodeURIComponent(current.id)+'&start='+Math.floor(index/32)*32);
      if(current!==replay||request!==seekRequest)return;
      current.start=page.start;current.snapshots=page.snapshots;
    } catch(error){
      if(request===seekRequest){stopPlayback();$('replayInfo').textContent=error.message;}
      return;
    }
  }
  showReplay();
  if(playing && index+1<current.total)playbackTimer=setTimeout(()=>seekFrame(index+1),250);
  else stopPlayback();
}
$('playFrames').onclick=()=>{
  if(playing)return stopPlayback();
  playing=true;$('playFrames').textContent='暂停播放';
  const index=Number($('replaySlider').value);
  seekFrame(index+1>=replay.total?0:index+1);
};
$('replaySlider').oninput=()=>{stopPlayback();seekFrame(Number($('replaySlider').value));};
for(const [id,step] of [['prevFrame',-1],['nextFrame',1],['lastFrame',Infinity]]) {
  $(id).onclick=()=>{stopPlayback();seekFrame(Number($('replaySlider').value)+step);};
}
action('exitReplay',async()=>{
  cancelReplayLoad();replay=null;if($('frameControls'))$('frameControls').hidden=true;if(runningMap)documentMap=runningMap;runningMap=null;
  const draft=replayDraft;replayDraft=null;
  if(draft && 'liveState' in draft)state=draft.liveState;
  selected=draft?.selected||null;refresh(draft?.floor);
  if(draft) {
    taskBeds.clear();for(const bed of draft.beds)taskBeds.add(bed);
    taskMapId=draft.mapId;taskRequestId=draft.requestId;$('taskNotes').value=draft.notes;
    showTaskPanel('taskEditor',draft.taskOpen);showTaskPanel('savedTaskQueue',draft.queueOpen);refreshTaskBeds();
    for(const value of draft.inspector){const input=$(value.id);if(input){input.value=value.value;if(input.type==='checkbox')input.checked=value.checked;}}
  }
  await compile();
  if(typeof renderState==='function')renderState();
});
async function initialize(){
  const [maps,config,capabilities]=await Promise.all([api('/api/maps'),api('/api/editor/config'),api('/api/capabilities').catch(()=>api('/api/state'))]);
  versions=maps;
  configuration=config;
  configureTaskForm(capabilities);
  const lastSelected=localStorage.getItem('ward-editor-map-version');
  const savedMaps=versions.filter(m=>!isHospitalTemplate(m));
  const enabled=configuration.instances.filter(car=>car.enabled!==false && car.parking_id);
  const compatible=map=>enabled.length>0 && enabled.every(car=>map.floors.some(level=>
    level.id===car.floor_id && level.objects.some(o=>o.kind==='parking' && !o.charger && o.id===car.parking_id)));
  const fleetMap=savedMaps.filter(compatible).sort((a,b)=>b.version-a.version)[0];
  const initialMap=savedMaps.find(m=>mapVersionKey(m)===lastSelected)||fleetMap||savedMaps[0];
  if (!initialMap) localStorage.removeItem('ward-editor-map-version');
  documentMap=initialMap ? clone(initialMap) : await api('/api/maps/blank',{name:'自定义病区'});
  delete documentMap.display_name;mapOptions();refresh();configOptions();
  if (['overview','map','monitor'].includes(document.body.dataset.workspaceView)) setBuildingOverview(true);
  await compile();
  notice('');
  window.setInterval(()=>void refreshWorkbenchBeds(true), 5000);
  window.addEventListener('focus',()=>void refreshWorkbenchBeds(true));
  document.addEventListener('visibilitychange',()=>void refreshWorkbenchBeds(true));
  const events=new EventSource('/api/stream');
  events.onopen=()=>{if(typeof workspaceSetConnection==='function')workspaceSetConnection(true);};
  events.onerror=()=>{if(typeof workspaceSetConnection==='function')workspaceSetConnection(false);};
  events.onmessage=event=>{
    if(replay){
      if(replayDraft){
        replayDraft.liveState=JSON.parse(event.data);
        renderMqtt(replayDraft.liveState.mqtt_status,true);
      }
      return;
    }
    const previous=state;
    state=JSON.parse(event.data);
    if(state.error){notice(state.error);return;}
    if(pendingRun && state.preparation_error){
      pendingRun=null;
      notice('准备巡查失败：'+state.preparation_error);
    }
    if(pendingEndRun) {
      const result=pendingEndRun.commandId && state.events?.findLast(item=>
        item.command_id===pendingEndRun.commandId && item.event==='command_rejected');
      if(result || state.ended || state.run_id!==pendingEndRun.runId) pendingEndRun=null;
      if(result) notice(result.reason==='unsupported command'
        ? '当前工作台服务尚未加载结束功能，请重启服务后重试。' : result.reason);
    }
    if(previous?.run_id && previous.run_id!==state.run_id) {
      loadTaskRecords().catch(error=>taskFeedback(error.message));
    }
    if(state.ended && matchesCurrentMapRun() && (!previous?.ended || previous.run_id!==state.run_id)) {
      notice('本次巡查已结束，记录已保存。');
      loadTaskRecords().catch(error=>taskFeedback(error.message));
    }
    if(pendingRun&&state.run_id!==pendingRun.previousRun&&state.map_id===pendingRun.id&&state.map_version===pendingRun.version){
      pendingRun=null;notice('已准备巡查。请在运行监控中点击「启动巡查」。');
    }
    if(state.robots)renderState();
  };
}
window.addEventListener('DOMContentLoaded',()=>initialize().catch(error=>notice(error.message)),{once:true});
