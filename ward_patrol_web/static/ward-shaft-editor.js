'use strict';
// Adapted from the 本草智仓 warehouse elevator editor.

function createElevatorEditor($, {getFloors, getElevators, startPlacement, commit}) {
    const dialog=$("elevator-dialog");
    const form=$("elevator-form");
    const list=$("elevator-list");
    const place=$("place-elevator");
    const precise=$("elevator-numeric");
    const edit=$("edit-elevator");
    const error=$("elevator-error");
    const dimensions=$("elevator-dimensions");
    let current=null;
    let listed=null;
    function nextCode() {
        const used=new Set(getElevators().map(lift=>lift.code));
        let number=1;
        while (used.has(`LIFT-${String(number).padStart(2,"0")}`)) number++;
        return `LIFT-${String(number).padStart(2,"0")}`;
    }
    function draft(point,level,end) {
        const stops=[level,level===getFloors().length ? level-1 : level+1].sort((a,b)=>a-b);
        return {id:"",kind:"elevator",angle:0,code:nextCode(),...elevatorFootprint(point,end),
            door_side:"south",door_width:1.2,door_height:2.1,approach_depth:1,max_load_kg:250,max_robots:1,stops};
    }
    function open(lift, candidate) {
        current=lift;
        const floors=getFloors();
        const defaults=lift ?? candidate;
        for (const field of ["code","x","y","length","width","door_width","door_side"]) {
            form.elements.namedItem(field).value=defaults[field];
        }
        form.elements.door_height.value=defaults.door_height ?? 2.1;
        form.elements.approach_depth.value=defaults.approach_depth ?? 1;
        form.elements.max_load_kg.value=defaults.max_load_kg ?? 250;
        form.elements.max_robots.value=defaults.max_robots ?? 1;
        $("elevator-stops").replaceChildren(...floors.map(floor=>{
            const label=document.createElement("label");
            const input=document.createElement("input");
            input.type="checkbox";
            input.name="stop";
            input.value=floor.level;
            input.checked=defaults.stops.includes(floor.level);
            label.append(input,`${floor.level}F`);
            return label;
        }));
        $("elevator-title").textContent=lift ? `编辑电梯 ${lift.code}` : "按数值放置电梯";
        $("delete-elevator").hidden=!lift;
        dimensions.open=!lift;
        error.hidden=true;
        showShaftHeight();
        dialog.showModal();
    }
    function showShaftHeight() {
        const stops=new FormData(form).getAll("stop").map(Number);
        $("elevator-shaft-height").textContent=stops.length>=2
            ? `井道跨度 ${getFloors().slice(stops[0]-1,stops.at(-1)).reduce((sum,floor)=>sum+(floor.height ?? 3),0).toFixed(2)} m`
            : "请选择至少两个停靠楼层。";
    }
    $("elevator-stops").addEventListener("change",showShaftHeight);
    form.addEventListener("invalid",event=>{
        if (dimensions.contains(event.target)) dimensions.open=true;
    },true);
    function problem(message) {
        error.textContent=message;
        error.hidden=false;
    }
    function save(lift) {
        const item=lift.id ? lift : {...lift,id:crypto.randomUUID()};
        const existing=getElevators();
        const next=existing.some(value=>value.id===item.id)
            ? existing.map(value=>value.id===item.id ? item : value) : [...existing,item];
        return commit(next,`已设置电梯 ${item.code}，停靠 ${item.stops.map(level=>`${level}F`).join("、")}。`,item.id);
        
    }
    form.addEventListener("submit",async event=>{
        event.preventDefault();
        const fields=new FormData(form);
        const lift={id:current?.id ?? "",kind:"elevator",angle:0,
            code:fields.get("code").trim().toUpperCase(), door_side:fields.get("door_side"),
            stops:fields.getAll("stop").map(Number),
        };
        for (const field of ["x","y","length","width","door_width","door_height","approach_depth","max_load_kg","max_robots"]) {
            lift[field]=Number(fields.get(field));
        }
        const others=getElevators().filter(item=>item.id!==lift.id);
        if (!/^[A-Z0-9][A-Z0-9_-]{0,23}$/.test(lift.code) || others.some(item=>item.code===lift.code)) {
            return problem("请输入未使用的电梯编号，可用字母、数字、下划线和连字符。");
        }
        const issue=elevatorProblem(lift,getFloors(),others);
        if (issue) return problem(issue);
        try {
            await save(lift);
            list.value=lift.id || getElevators().find(item=>item.code===lift.code)?.id || "";
            dialog.close();
        } catch (failure) { problem(failure.message); }
    });
    $("delete-elevator").addEventListener("click",async ()=>{
        if (!current || !window.confirm(`删除电梯 ${current.code} 及其各层井道？保存前可以撤销。`)) return;
        try {
            await commit(getElevators().filter(item=>item.id!==current.id),`已移除电梯 ${current.code}。`);
            dialog.close();
        } catch (failure) { problem(failure.message); }
    });
    place.addEventListener("click",startPlacement);
    precise.addEventListener("click",()=>{
        const level=getFloors()[documentMap.floors.indexOf(floor())];
        if (level) open(null,draft({x:level.length/2,y:level.width/2},level.level));
    });
    edit.addEventListener("click",()=>{
        const lift=getElevators().find(item=>item.id===list.value);
        if (lift) open(lift);
    });
    function render(elevators, floorCount, is3D, placing) {
        if (listed!==elevators) {
            listed=elevators;
            const selected=list.value;
            const options=elevators.map(lift=>new Option(
                `${lift.code} · ${lift.stops.map(level=>`${level}F`).join(" / ")}`,lift.id));
            list.replaceChildren(...(options.length ? options : [new Option("暂无电梯","")]));
            if (elevators.some(item=>item.id===selected)) list.value=selected;
        }
        list.disabled=edit.disabled=!elevators.length;
        place.disabled=precise.disabled=is3D || floorCount<2;
        place.setAttribute("aria-pressed",String(placing));
        const text=floorCount<2 ? "至少有两层楼才能放置电梯。" : "";
        if ($("elevator-help").textContent!==text) $("elevator-help").textContent=text;
    }
    return {draft, open, render, save};
}
function elevatorFootprint(start,end) {
  if (!end) return {...start,length:2.2,width:2.4};
  return {x:(start.x+end.x)/2,y:(start.y+end.y)/2,
    length:Math.abs(end.x-start.x),width:Math.abs(end.y-start.y)};
}

function shaftAccess(lift) {
  const [dx,dy]={north:[0,-1],east:[1,0],south:[0,1],west:[-1,0]}[lift.door_side];
  const offset=((dx ? lift.length : lift.width)+lift.approach_depth)/2;
  return {x:lift.x+dx*offset,y:lift.y+dy*offset,
    length:dx ? lift.approach_depth : lift.door_width,
    width:dy ? lift.approach_depth : lift.door_width};
}

function shaftMarker(item) {
  return !!item && ['elevator','waiting','exit'].includes(item.kind);
}

function shaftMarkers(lift) {
  return new Set(Object.values(lift.landings).flatMap(landing=>
    [landing.entrance_id,landing.waiting_id,landing.exit_id]));
}

function elevatorProblem(lift, floors, others) {
  if (lift.stops.length<2) return '请选择至少两个停靠楼层。';
  if (lift.door_width>(['north','south'].includes(lift.door_side)?lift.length:lift.width)) {
    return '门净宽不能超过井道门侧宽度。';
  }
  const ignored=shaftMarkers(documentMap.elevators.find(item=>item.id===lift.id) || {landings:{}});
  for (const level of floors.slice(lift.stops[0]-1,lift.stops.at(-1))) {
    const stop=lift.stops.includes(level.level);
    if (stop && lift.door_height>level.height) return level.level+'F 的净高低于电梯门净高。';
    const reserved=stop ? [lift,shaftAccess(lift)] : [lift];
    const overlappingShafts=others.filter(item=>item.stops[0]<=level.level && item.stops.at(-1)>=level.level)
      .flatMap(item=>item.stops.includes(level.level)?[item,shaftAccess(item)]:[item]);
    const bounds=level.objects.filter(item=>!ignored.has(item.id)&&
      ['wall','bed','furniture','parking','service','forbidden'].includes(item.kind)).map(item=>{
      const corners=footprintCorners(item);
      const x=corners.map(point=>point[0]), y=corners.map(point=>point[1]);
      return {x:item.x+level.length/2,y:level.width/2-item.y,length:Math.max(...x)-Math.min(...x),
        width:Math.max(...y)-Math.min(...y)};
    });
    for (const area of reserved) {
      if (area.x-area.length/2<0 || area.x+area.length/2>level.length ||
          area.y-area.width/2<0 || area.y+area.width/2>level.width ||
          [...bounds,...overlappingShafts].some(item=>
            Math.abs(item.x-area.x)<(item.length+area.length)/2-.001 &&
            Math.abs(item.y-area.y)<(item.width+area.width)/2-.001)) {
        return level.level+'F 的井道或门前等候区越界，或与物件重叠。';
      }
    }
  }
  return '';
}

function wardShaftDrafts() {
  return documentMap.elevators.map(lift=>{
    const stops=lift.served_floors.map(id=>documentMap.floors.findIndex(level=>level.id===id)+1)
      .filter(Boolean).sort((a,b)=>a-b);
    if (lift.shaft) return {...lift.shaft,id:lift.id,code:lift.name,stops};
    const level=documentMap.floors.find(item=>item.objects.some(obj=>obj.id===lift.landings[item.id]?.entrance_id));
    const entry=level?.objects.find(obj=>obj.id===lift.landings[level.id]?.entrance_id);
    const waiting=level?.objects.find(obj=>obj.id===entry?.waiting_id);
    const dx=(waiting?.x??0)-(entry?.x??0), dy=(waiting?.y??0)-(entry?.y??0);
    return {id:lift.id,code:lift.name,stops,x:(level?.width??floor().width)/2+(entry?.x??0),
      y:(level?.height??floor().height)/2-(entry?.y??0),length:Math.max(2.2,lift.default_width),width:2.4,
      door_side:Math.abs(dx)>Math.abs(dy)?(dx>0?'east':'west'):(dy>0?'north':'south'),
      door_width:lift.default_width,door_height:2.1,approach_depth:1,max_robots:lift.capacity||1,max_load_kg:250};
  });
}

function shaftLanding(level,shaft,existing) {
  const {x,y}=shaftAccess(shaft);
  const acrossX=['north','south'].includes(shaft.door_side);
  const offset=Math.min(.4,shaft.door_width/4);
  const marker=(kind,id,px,py,size)=>({id:id||uid(),kind,x:px-level.width/2,y:level.height/2-py,
    width:size,height:size,rotation:0});
  const entry=marker('elevator',existing?.entrance_id,shaft.x,shaft.y,shaft.door_width);
  const waiting=marker('waiting',existing?.waiting_id,x-(acrossX?offset:0),y-(acrossX?0:offset),.25);
  const exit=marker('exit',existing?.exit_id,x+(acrossX?offset:0),y+(acrossX?0:offset),.35);
  Object.assign(entry,{name:shaft.code,lift_id:shaft.id,waiting_id:waiting.id,exit_id:exit.id});
  waiting.elevator_id=exit.elevator_id=entry.id;
  level.objects.push(entry,waiting,exit);
  return {entrance_id:entry.id,waiting_id:waiting.id,exit_id:exit.id,confirmed:true};
}

async function commitWardShafts(next,message,id) {
  if (shaftSaving || !workspaceAllowsEditing()) throw Error('当前无法修改电梯。');
  const original=documentMap, revision=compileRevision, candidate=clone(original);
  const previous=candidate.elevators.find(lift=>id ? lift.id===id : !next.some(item=>item.id===lift.id));
  if (previous) {
    const ids=shaftMarkers(previous);
    for (const level of candidate.floors) level.objects=level.objects.filter(item=>!ids.has(item.id));
    candidate.elevators=candidate.elevators.filter(lift=>lift.id!==previous.id);
  }
  if (id) {
    const shaft=next.find(item=>item.id===id);
    const served=shaft.stops.map(number=>candidate.floors[number-1]);
    const landings=Object.fromEntries(served.map(level=>[level.id,shaftLanding(level,shaft,previous?.landings[level.id])]));
    candidate.elevators.push({id,name:shaft.code,shaft,served_floors:served.map(level=>level.id),
      default_width:shaft.door_width,capacity:shaft.max_robots,landings});
  }
  shaftSaving=true;
  try {
    const result=await api('/api/maps/compile',candidate);
    if (!result.validation.valid) throw Error([...result.validation.structure,...result.validation.geometry][0]);
    if (documentMap!==original || compileRevision!==revision) throw Error('地图已改变，请重新打开电梯编辑器。');
    checkpoint();
    documentMap=candidate;
    selected=null;
    rememberLiftPlacements(false);
    dirty();
    compiled=result.floors;
    checkedGeometry={...result.validation,map:documentMap};
    refresh();
    notice(message);
  } finally { shaftSaving=false; }
}

let shaftSaving=false, shaftPlacement=null;
const shaftDialog=$('elevator-dialog');
$('cancel-elevator').onclick=()=>shaftDialog.close();
const wardShaftEditor=createElevatorEditor($,{
  getFloors:()=>documentMap.floors.map((level,index)=>({level:index+1,height:3,length:level.width,
    width:level.height,objects:level.objects})),
  getElevators:wardShaftDrafts,
  startPlacement:()=>{
    if (buildingOverview) setBuildingOverview(false);
    setBuildMode('select');
    shaftPlacement=shaftPlacement?null:{level:floor()};
    notice(shaftPlacement?'在画布点击放置井道，或拖出矩形指定尺寸。':'已取消放置。');
    renderElevatorManager();
  },
  commit:commitWardShafts
});
function renderElevatorManager() {
  if (!documentMap) return;
  wardShaftEditor.render(wardShaftDrafts(),documentMap.floors.length,!workspaceAllowsEditing(),!!shaftPlacement);
  $('edit-elevator').disabled ||= !workspaceAllowsEditing();
}
function openWardShaft(id) {
  const lift=wardShaftDrafts().find(item=>item.id===id);
  if (lift) wardShaftEditor.open(lift);
}
function shaftPoint(event) {
  const [x,y]=world(event);
  return {x:snap(x+floor().width/2),y:snap(floor().height/2-y)};
}
canvas.addEventListener('pointerdown',event=>{
  if (!shaftPlacement) return;
  if (shaftPlacement.level!==floor() || !workspaceAllowsEditing() || buildingOverview) {
    shaftPlacement=null;renderElevatorManager();return;
  }
  if (event.button!==0) return;
  event.stopImmediatePropagation();
  shaftPlacement.start=shaftPoint(event);
  canvas.setPointerCapture(event.pointerId);
},true);
canvas.addEventListener('pointermove',event=>{
  if (!shaftPlacement?.start) return;
  event.stopImmediatePropagation();
  shaftPlacement.end=shaftPoint(event);
  draw();
},true);

function drawShaftPlacement() {
  if (!shaftPlacement?.end) return;
  const level=floor();
  const toWard=({x,y})=>[x-level.width/2,level.height/2-y];
  const [x1,y1]=toWard(shaftPlacement.start), [x2,y2]=toWard(shaftPlacement.end);
  polygon([[x1,y1],[x2,y1],[x2,y2],[x1,y2]].map(pos=>point(...pos)),
    '#78b9b558','#24788a');
}
canvas.addEventListener('pointerup',event=>{
  if (!shaftPlacement?.start) return;
  event.stopImmediatePropagation();
  const {start,level}=shaftPlacement;
  shaftPlacement=null;
  renderElevatorManager();
  draw();
  if (level!==floor() || !workspaceAllowsEditing()) return;
  const end=shaftPoint(event);
  wardShaftEditor.open(null,wardShaftEditor.draft(start,documentMap.floors.indexOf(level)+1,
    Math.hypot(end.x-start.x,end.y-start.y)>.15 ? end : undefined));
},true);
canvas.addEventListener('pointercancel',()=>{shaftPlacement=null;renderElevatorManager();draw();});
