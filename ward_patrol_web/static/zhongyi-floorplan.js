// Scene renderer from E:/bigproject/zhongyi/static/floorplan.js.
const ZhongyiFloorplan = (() => {
const rad = degrees => degrees * Math.PI / 180;
const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const AREA_STYLES = {
    receiving: {label:"收货区", fill:"#d6ebf0", line:"#317487"},
    staging: {label:"待检暂存区", fill:"#f8ebcc", line:"#997124"},
    dispatch: {label:"出库区", fill:"#dfebdd", line:"#497a54"},
    aisle: {label:"主通道", fill:"#e2eaf1", line:"#647b95"},
    forbidden: {label:"禁行区", fill:"#f3d9d9", line:"#a54343"},
    one_way: {label:"单向区", fill:"#f4ebcf", line:"#907333"},
    single_lane: {label:"单车通道", fill:"#e0e5f6", line:"#636e9b"},
    service: {label:"巡检点", fill:"#d9eee3", line:"#347454"},
    waiting: {label:"候梯点", fill:"#f4ebcf", line:"#907333"},
    exit: {label:"出梯区", fill:"#dcecf1", line:"#438498"},
};
const ZONE_COLORS = [
    "#207d75", "#456eaa", "#765a9a", "#a16631", "#497c50", "#a34b63",
    "#50669a", "#87762a", "#985547", "#386b86", "#8b4f8c", "#667940",
];
const CUTAWAY_WALLS = ["#6d8790","#819ba1","#adbec1"];
const FULL_WALLS = ["#6d879080","#819ba180","#adbec180"];
const RACK_DEFAULTS = {length:1.2,width:.65,height:2,levels:3};
const ELEVATOR_DIRECTIONS = {north:[0,-1], east:[1,0], south:[0,1], west:[-1,0]};
const EQUIPMENT = {
    conveyor:{length:3,width:.85,height:.85,label:"输送线",short:"输送"},
    workbench:{length:1.8,width:.8,height:.95,label:"复核台",short:"复核"},
};

const FIXTURES = {...EQUIPMENT, column:{length:.45,width:.45}, parking:{length:1.15,width:1.15,height:.02}};
const ROBOT_BODIES = {handling:{length:.68,width:.62,height:1.7,color:"#2a806e"},
    monitor:{length:.59,width:.51,height:.55,color:"#346d98"}};

function robotBody(obj) {
    return obj.robotBody ?? ROBOT_BODIES[obj.robot_type] ?? ROBOT_BODIES.monitor;
}

function robotParts(obj) {
    const type=obj.robot_type;
    if (obj.robotBody) {
        const {body,length,width,height,color}=obj.robotBody;
        const base=[0,0,length,width,.02,height*.29,["#253c45","#425761","#677e85"]];
        const shell=[0,0,length*.90,width*.84,height*.29,height*(body==="compact"?.74:.52),
            [color,color,color]];
        const lens=["#2b6572","#4b919d","#89dbd3"];
        if (body==="mast") return [base,shell,
            [-length*.10,0,length*.14,width*.17,height*.52,height*.87,["#465e65","#637b81","#879b9f"]],
            [-length*.10,0,length*.34,width*.46,height*.87,height,lens]];
        if (body==="utility") return [base,shell,
            [0,0,length*.68,width*.71,height*.52,height*.79,["#5a6f72","#798b8c","#b3c3be"]],
            [length*.25,0,length*.15,width*.39,height*.79,height,lens]];
        return [base,shell,[length*.17,0,length*.29,width*.39,height*.74,height,lens]];
    }
    const base=[0,0,ROBOT_BODIES[type].length,ROBOT_BODIES[type].width,.025,.20,["#253c45","#425761","#677e85"]];
    if (type==="handling") return [base,
        [0,0,.51,.49,.20,.52,["#258071","#3b9786","#83bfb0"]],
        [-.18,-.18,.09,.08,.52,1.7,["#4e656d","#6d8489","#9daeb1"]],
        [-.18,.18,.09,.08,.52,1.7,["#4e656d","#6d8489","#9daeb1"]],
        [-.02,0,.38,.51,1.10,1.16,["#427671","#4f8981","#acd0c5"]],
        [-.17,0,.12,.46,1.61,1.7,["#27564e","#357466","#63a392"]],
    ];
    return [base,
        [.01,0,.49,.43,.20,.39,["#376e99","#4d87ad","#83b2cc"]],
        [-.065,0,.21,.22,.39,.48,["#40545f","#526e80","#7397aa"]],
        [-.065,0,.14,.15,.48,.55,["#2b6572","#408297","#7de3df"]],
    ];
}

function objectHeight(obj, ceiling=3) {
    if (obj.kind==="robot") return robotBody(obj).height;
    return obj.height ?? (obj.kind==="rack" ? RACK_DEFAULTS.height : obj.kind==="area" ? 0
        : FIXTURES[obj.kind]?.height ?? ceiling);
}

function rackSpec(obj) {
    return {...Object.fromEntries(Object.entries(RACK_DEFAULTS).map(([key,value])=>[key,obj[key] ?? value])),
        columns:rackColumns(obj)};
}

function rackColumns(rack) {
    return rack.columns ?? Math.max(1,Math.min(5,Math.round((rack.length ?? RACK_DEFAULTS.length)/.65)));
}

function rackShelfLayout({length,width,height,levels,columns}) {
    const pitch=height/levels, post=Math.min(.07,length*.12,width*.12);
    const cell=(length-post)/columns;
    return {
        pitch, post, cell, deck:Math.min(.055,pitch*.16),
        dividers:Array.from({length:columns-1},(_,index)=>({
            x:-(length-post)/2+cell*(index+1), length:Math.min(.025,cell*.18),
            width:width*.88, height:Math.min(.14,pitch*.28),
        })),
    };
}

function rackTierGoods(rack, tier) {
    if (rack.state!=="stocked") return [];
    return rack.slots ? Object.entries(rack.slots).filter(([,goods])=>goods.tier===tier)
        .map(([slot,goods])=>({...goods,slot})) : Array.from({length:rackColumns(rack)},(_,index)=>({column:index+1}));
}

function elevatorPortal(lift) {
    const [dx,dy]=ELEVATOR_DIRECTIONS[lift.door_side];
    const edge=(dx ? lift.length : lift.width)/2;
    const door={x:lift.x+dx*edge,y:lift.y+dy*edge};
    const offset=Math.min(.65,(lift.approach_depth ?? 1)*.75);
    return {door, approach:{x:door.x+dx*offset,y:door.y+dy*offset}, dx, dy};
}

function elevatorAccess(lift) {
    const {door,dx,dy}=elevatorPortal(lift);
    const depth=lift.approach_depth ?? 1;
    return {kind:"obstacle",angle:0,x:door.x+dx*depth/2,y:door.y+dy*depth/2,
        length:dx ? depth : lift.door_width,width:dy ? depth : lift.door_width};
}

function resetView(view) {
    Object.assign(view, {zoom:1, x:0, y:0, yaw:view.is3D ? rad(-22) : 0, tilt:.62});
}

function beginOrbit(event, view) {
    return {pointer:event.pointerId, x:event.clientX, y:event.clientY,
        yaw:view.yaw, tilt:view.tilt, dragged:false};
}

function dragOrbit(gesture, event) {
    if (event.pointerId!==gesture.pointer) return null;
    const dx=event.clientX-gesture.x, dy=event.clientY-gesture.y;
    if (!gesture.dragged && Math.hypot(dx,dy)<4) return null;
    gesture.dragged=true;
    return {yaw:gesture.yaw+dx*.009, tilt:clamp(gesture.tilt+dy*.003,.25,.92)};
}

function local(obj, x, y) {
    const a = rad(obj.angle);
    return {x: obj.x + x * Math.cos(a) - y * Math.sin(a),
        y: obj.y + x * Math.sin(a) + y * Math.cos(a)};
}

function dimensions(obj) {
    if (obj.kind === "robot") {
        const {length,width}=robotBody(obj);
        return [length,width];
    }
    if (obj.kind === "wall") return [obj.size, obj.width ?? .18];
    if (["area","obstacle","elevator"].includes(obj.kind)) return [obj.length, obj.width];
    if (obj.kind === "rack") return [obj.length ?? RACK_DEFAULTS.length,obj.width ?? RACK_DEFAULTS.width];
    const defaults=FIXTURES[obj.kind] ?? FIXTURES.parking;
    return [obj.length ?? defaults.length,obj.width ?? defaults.width];
}

function footprint(obj, start, end) {
    const [length, width] = dimensions(obj);
    return [local(obj, start ?? -length/2, -width/2), local(obj, end ?? length/2, -width/2),
        local(obj, end ?? length/2, width/2), local(obj, start ?? -length/2, width/2)];
}

function bounds(points) {
    return {left: Math.min(...points.map(p => p.x)), top: Math.min(...points.map(p => p.y)),
        right: Math.max(...points.map(p => p.x)), bottom: Math.max(...points.map(p => p.y))};
}

function zoneOutlines(objects) {
    const groups = new Map();
    for (const obj of objects) {
        if (!obj.zone) continue;
        if (!groups.has(obj.zone)) groups.set(obj.zone, []);
        groups.get(obj.zone).push(obj);
    }
    return Array.from(groups, ([code, racks]) => {
        const rect = bounds(racks.flatMap(rack => footprint(rack)));
        const pad = .16;
        return {code, racks, rect: {left:rect.left-pad, top:rect.top-pad,
            right:rect.right+pad, bottom:rect.bottom+pad}};
    });
}

function extraZoneColor(index) {
    const hue = (index * 137.50776405) % 360;
    const lightness = [.39, .35, .43][index % 3];
    const saturation = [.55, .46][index % 2];
    const channel = offset => {
        const k = (offset + hue / 30) % 12;
        const chroma = saturation * Math.min(lightness, 1 - lightness);
        const value = lightness - chroma * Math.max(-1, Math.min(k - 3, 9 - k, 1));
        return Math.round(255 * value).toString(16).padStart(2, "0");
    };
    return `#${channel(0)}${channel(8)}${channel(4)}`;
}

function zonePalette(floors) {
    const keys = new Set(floors.flatMap(floor => floor.zone_order ?? []));
    for (const floor of floors) {
        for (const {zone} of floor.objects) if (zone) keys.add(zone);
    }
    const used = new Set();
    let next = 0;
    return new Map(Array.from(keys, (key, index) => {
        let color = ZONE_COLORS[index];
        if (!color) {
            do { color = extraZoneColor(next++); } while (used.has(color));
        }
        used.add(color);
        return [key, color];
    }));
}

function wallBetween(id, a, b) {
    return {id, kind: "wall", x: (a.x + b.x)/2, y: (a.y + b.y)/2, size: distance(a,b),
        angle: (Math.atan2(b.y-a.y,b.x-a.x)*180/Math.PI + 360)%360, doors: []};
}

function localCoordinates(obj, p) {
    const world = {x: p.x - obj.x, y: p.y - obj.y};
    const a = rad(obj.angle);
    const x = world.x*Math.cos(a) + world.y*Math.sin(a);
    const y = world.y*Math.cos(a) - world.x*Math.sin(a);
    return {x, y};
}

function hit(obj, p, slop) {
    const {x, y} = localCoordinates(obj, p);
    const [length, width] = dimensions(obj);
    return Math.abs(x) <= length/2+slop && Math.abs(y) <= width/2+slop;
}

function looseEnds(objects) {
    const walls = objects.filter(o => o.kind === "wall");
    return walls.flatMap(wall => [-wall.size/2, wall.size/2].map(end => local(wall,end,0))
        .filter(p => !walls.some(other => other !== wall && hit(other,p,.05))));
}

function wallSegments(obj) {
    const spans = [];
    let start = -obj.size/2;
    for (const [a,b,height] of obj.doors) {
        const low = a - obj.size/2, high = b - obj.size/2;
        if (low > start) spans.push([start,low,false]);
        spans.push([low,high,true,height]);
        start = high;
    }
    if (start < obj.size/2) spans.push([start,obj.size/2,false]);
    return spans;
}

function wallSolids(obj, clearance=0, ceiling=3) {
    const top=objectHeight(obj,ceiling);
    return wallSegments(obj).filter(([, , door,height])=>!door || ((height ?? 2.1)<top && (height ?? 2.1)<clearance)).map(([a,b])=>({
        ...obj, ...local(obj, (a+b)/2, 0), size:b-a,
    }));
}

function createScene(canvas, existingBuffer = false) {
    let expansionStart=null, expansionFrame=null;
    function expand(enabled, repaint) {
        if (expansionFrame!==null) cancelAnimationFrame(expansionFrame);
        expansionFrame=null;
        expansionStart=enabled && !window.matchMedia("(prefers-reduced-motion: reduce)").matches
            ? performance.now() : null;
        function frame() {
            repaint();
            if (expansionStart!==null && performance.now()-expansionStart<2150)
                expansionFrame=requestAnimationFrame(frame);
            else if (expansionStart!==null) {
                expansionStart=null;
                repaint();
            }
        }
        frame();
    }
    const ctx = canvas.getContext("2d");
    let width = 1, height = 1;
    let surfaces = [];
    function resize() {
        if (existingBuffer) {
            width = canvas.width;
            height = canvas.height;
            return;
        }
        const ratio = window.devicePixelRatio || 1;
        width = canvas.clientWidth;
        height = canvas.clientHeight;
        canvas.width = Math.round(width*ratio);
        canvas.height = Math.round(height*ratio);
        ctx.setTransform(ratio,0,0,ratio,0,0);
    }
    function camera(plan, view, buildingHeight) {
        const c = Math.cos(view.yaw), s = Math.sin(view.yaw);
        const tilt = view.is3D ? view.tilt : 1;
        const ceiling=plan.height ?? 3;
        const visibleObjects=plan.objects.reduce((height,obj)=>obj.kind==="wall" && view.walls!=="full" ? height
            : Math.max(height,objectHeight(obj,ceiling)),2.2);
        const visibleHeight=buildingHeight ?? (plan.elevators?.length ? Math.max(ceiling,visibleObjects) : visibleObjects);
        const rise = visibleHeight * Math.sqrt(1-tilt*tilt);
        const span = [plan.length*Math.abs(c)+plan.width*Math.abs(s),
            (plan.length*Math.abs(s)+plan.width*Math.abs(c))*tilt+rise];
        const scale = Math.max(.1,Math.min((width-48)/span[0],(height-82)/span[1]))*view.zoom;
        const center = {x:width/2+view.x,y:height/2+view.y+rise*scale/2};
        const project = (p, z=0) => {
            const x = p.x-plan.length/2, y = p.y-plan.width/2;
            return {x:center.x+(x*c-y*s)*scale,
                y:center.y+((x*s+y*c)*tilt-z*Math.sqrt(1-tilt*tilt))*scale,
                depth:(x*s+y*c)*Math.sqrt(1-tilt*tilt)+z*tilt};
        };
        const unproject = p => {
            const x = (p.x-center.x)/scale, y = (p.y-center.y)/scale;
            return {x:x*c+y*s+plan.length/2,y:-x*s+y*c+plan.width/2};
        };
        return {scale,project,unproject};
    }
    function draw(plan, view, selected, ghost, focusZone, activeZone, zoneLabels = {}, layer = null, projection = null) {
        const {project,scale} = layer ?? projection ?? camera(plan,view);
        const focused = code => focusZone instanceof Set ? focusZone.has(code) : code === focusZone;
        const fullWalls=view.is3D && view.walls==="full";
        const upperFloor=layer && plan.level>1;
        const progress=clamp(view.wallBuildProgress ?? 1,0,1);
        const wallRise=layer?.rise ?? progress*progress*(3-2*progress);
        const floor = [{x:0,y:0},{x:plan.length,y:0},{x:plan.length,y:plan.width},{x:0,y:plan.width}];
        if (!layer) {
            surfaces = [];
            ctx.clearRect(0,0,width,height);
        }
        function shape(points, fill, stroke, line=1, dash=[], close=true) {
            ctx.beginPath();
            points.forEach((point,i) => i ? ctx.lineTo(point.x,point.y) : ctx.moveTo(point.x,point.y));
            if (close && points.length > 2) ctx.closePath();
            if (fill) { ctx.fillStyle = fill; ctx.fill(); }
            if (stroke) { ctx.strokeStyle=stroke; ctx.lineWidth=line; ctx.setLineDash(dash); ctx.stroke(); ctx.setLineDash([]); }
        }
        function box(rect, fill, stroke, dash=[]) {
            shape([{x:rect.left,y:rect.top},{x:rect.right,y:rect.top},{x:rect.right,y:rect.bottom},
                {x:rect.left,y:rect.bottom}].map(p => project(p)),fill,stroke,2,dash);
        }
        function caption(p,label,color,background,size=11) {
            ctx.font = `${size===11 ? 600 : 700} ${size}px Microsoft YaHei, sans-serif`;
            ctx.textAlign = "center";
            ctx.textBaseline = "middle";
            if (background) {
                const labelWidth=ctx.measureText(label).width+13;
                ctx.fillStyle=background;
                const labelHeight=size+5;
                ctx.fillRect(p.x-labelWidth/2,p.y-labelHeight/2,labelWidth,labelHeight);
            }
            ctx.fillStyle=color;
            ctx.fillText(label,p.x,p.y);
        }
        const floorScreen=floor.map(p=>project(p));
        const stoppedLifts=view.dispatchState?.stale ? [] : view.dispatchState?.lifts?.filter(
            lift=>lift.stopped_floor===plan.level) ?? [];
        const stoppedIds=new Set(stoppedLifts.map(lift=>lift.id));
        const stoppedHere=stoppedIds.size>0;
        const stopYellow="#eaff00", stopEdge="#53621b";
        if (view.is3D) {
            shape(floorScreen.map(p=>({x:p.x+7,y:p.y+11})), "#203a4a22");
            for (let i=0;i<4;i++) {
                const a=floor[i], b=floor[(i+1)%4];
                if ((floorScreen[i].y+floorScreen[(i+1)%4].y)/2 < project({x:plan.length/2,y:plan.width/2}).y) continue;
                shape([project(a),project(b),project(b,-.23),project(a,-.23)],
                    stoppedHere ? stopYellow : "#758c91",stoppedHere ? stopEdge : "#687f84");
            }
        }
        const floorColor=view.is3D ? upperFloor ? fullWalls ? "#e0ebe667" : "#e0ebe6b8" : "#e1e7e4" : "#fbfcfa";
        shape(floorScreen,floorColor,stoppedHere ? stopYellow : "#93aaa6",stoppedHere ? 3 : 1);
        view.drawUnderlay?.();
        if (layer) surfaces.push({obj:{kind:"floor",level:plan.level},polygon:floorScreen,seeThrough:fullWalls && upperFloor});
        const gridStep=scale<21 ? 2 : 1;
        for (let x=gridStep;x<plan.length;x+=gridStep) shape([project({x,y:0}),project({x,y:plan.width})],null,view.is3D ? "#d2dcd7" : "#e5ede8");
        for (let y=gridStep;y<plan.width;y+=gridStep) shape([project({x:0,y}),project({x:plan.length,y})],null,view.is3D ? "#d2dcd7" : "#e5ede8");

        const faces = [];
        const extrude = (obj,points,bottom,top,palette,edge="#253b493d",topStroke=.65) => {
            if (top <= bottom) return;
            const low=points.map(p => project(p,bottom)), high=points.map(p => project(p,top));
            const push=(polygon,color,line=.65) => faces.push({obj,polygon,color,edge,line,seeThrough:fullWalls && obj.kind==="wall",
                depth:polygon.reduce((sum,p)=>sum+p.depth,0)/polygon.length});
            for (let i=0;i<4;i++) {
                const j=(i+1)%4;
                if (high[j].x>=high[i].x) continue;
                push([low[i],low[j],high[j],high[i]],palette[i%2]);
            }
            push(high,palette[2],topStroke);
        };
        function drawObject(obj, points, fill, stroke, line, dash) {
            const polygon = points.map(p => project(p));
            surfaces.push({obj, polygon});
            shape(polygon, fill, stroke, line, dash);
        }
        const zones = zoneOutlines(plan.objects);
        const zoneColors = layer?.zoneColors ?? zonePalette([plan]);
        const labels=[], bedLabels=[];
        const equipmentPalettes={conveyor:["#4e6871","#6d838c","#a7bdbe"],workbench:["#436c66","#57817a","#8bac9d"]};
        for (const obj of plan.objects.filter(o=>o.kind==="area")) {
            const style=AREA_STYLES[obj.area_type];
            const picked=selected.has(obj.id);
            const top=view.is3D ? objectHeight(obj) : 0;
            if (top>0) extrude(obj,footprint(obj),0,top,[style.line,style.line,style.fill]);
            else drawObject(obj,footprint(obj),style.fill,picked ? "#1a7569" : style.line,picked ? 2.6 : 1.3,
                obj.area_type==="aisle" ? [7,5] : []);
            if (obj.area_type==="aisle" && Math.min(...dimensions(obj)) >= 1) {
                const alongX=obj.length>=obj.width;
                const half=(alongX ? obj.length : obj.width)/2-.2;
                const ends=alongX ? [[-half,0],[half,0]] : [[0,-half],[0,half]];
                shape(ends.map(([x,y])=>project(local(obj,x,y),top)),null,style.line,1,[8,7]);
            }
            const slotCount = obj.area_type==="dispatch" ? obj.prescription_capacity : 0;
            if (slotCount) {
                const alongX = obj.length>=obj.width;
                const span = alongX ? obj.length : obj.width;
                const cross = alongX ? obj.width : obj.length;
                const at = (along, side=0) => alongX ? local(obj,along,side) : local(obj,side,along);
                for (let index=1; index<slotCount; index++) {
                    const along = span*(index/slotCount-.5);
                    const ends = [at(along,-cross*.46),at(along,cross*.46)];
                    const edge = ends.map(point=>project(point,top));
                    if (view.is3D) {
                        shape([...edge,project(ends[1],top+.16),project(ends[0],top+.16)], "#c7dcc9", style.line, .8);
                    } else {
                        shape(edge, null, style.line, 1.4);
                    }
                }
                if (span*scale/slotCount>=26 && cross*scale>=24) {
                    for (let index=0; index<slotCount; index++) {
                        const center=at(span*((index+.5)/slotCount-.5),cross*.15);
                        labels.push([project(center,top),String(index+1).padStart(3,"0"),style.line,"#fbfdfbec"]);
                    }
                }
            } else if (obj.area_type!=="aisle" && obj.length>=2.5 && obj.width>=1.7 && scale>=15) {
                const lanes=Math.min(6,Math.floor(obj.length/1.25));
                for (let i=1;i<lanes;i++) {
                    const x=-obj.length/2+obj.length*i/lanes;
                    shape([project(local(obj,x,-obj.width*.07),top),project(local(obj,x,obj.width*.39),top)],null,`${style.line}aa`,1);
                }
                shape([project(local(obj,-obj.length*.46,obj.width*.39),top),project(local(obj,obj.length*.46,obj.width*.39),top)],
                    null,`${style.line}aa`,1);
            }
            if (scale*Math.max(obj.length,obj.width)>70) {
                const ordered=obj.length>=obj.width ? [0,-obj.width/2+.30] : [-obj.length/2+.28,0];
                labels.push([project(local(obj,...ordered),top),slotCount ? `出库区 · ${slotCount} 位` : style.label,style.line,"#fbfdfbec"]);
            }
        }
        if (view.is3D) {
            for (const {code,rect} of zones) {
                const color=zoneColors.get(code);
                box(rect,code===activeZone || focused(code) ? `${color}55` : `${color}12`,
                    focused(code) ? color : `${color}a0`,[5,4]);
            }
        }
        const ends = view.is3D ? [] : looseEnds(plan.objects);
        for (const lift of plan.elevators ?? []) {
            const stop=lift.stops.includes(plan.level);
            const stopped=stoppedIds.has(lift.id);
            const points=footprint(lift);
            const color=stopped ? stopEdge : stop ? "#226c79" : "#67828a";
            const picked=selected.has(lift.id);
            if (view.is3D) {
                extrude(lift,points,0,layer?.span ?? plan.height ?? 3,stopped
                    ? ["#d4ef0066","#eaff0077","#efff54aa"] : ["#35687b55","#508ca266","#b4dae45e"],color);
                if (stop) {
                    const {door,dx,dy}=elevatorPortal(lift);
                    const depth=.045, width=lift.door_width;
                    const marker={...door,x:door.x+dx*depth/2,y:door.y+dy*depth/2,kind:"obstacle",angle:0,
                        length:dx ? depth : width,width:dy ? depth : width};
                    extrude(lift,footprint(marker),.025,Math.min(lift.door_height ?? 2.1,plan.height ?? 3),
                        stopped ? ["#b6ce00",stopYellow,"#f5ff76"] : ["#35687b","#528391","#89b3be"],color);
                }
            } else {
                if (stop) shape(footprint(elevatorAccess(lift)).map(p=>project(p)),"#bce1e933","#44808b",1,[4,3]);
                drawObject(lift,points,stopped ? stopYellow : stop ? "#bce1e9" : "#e1e9ea",
                    color,picked ? 3 : stop ? 2 : 1.3,stop ? [] : [5,4]);
                for (const [a,b] of [[0,2],[1,3]]) shape([project(points[a]),project(points[b])],null,"#33839288",1,[],false);
            }
            if (stopped || (!layer && scale>12) || scale>23) {
                labels.push([project(lift,view.is3D ? (plan.height ?? 3)+.05 : 0),
                    stopped ? `${lift.code} · ${plan.level}F` : stop ? lift.code : `${lift.code} · 井道`,
                    stopped ? "#30390d" : "#fff",stopped ? stopYellow : color]);
            }
            if (stop && !view.is3D) {
                const {door,approach,dx,dy}=elevatorPortal(lift);
                const half=lift.door_width/2;
                const edges=[-1,1].map(sign=>project({x:door.x+sign*dy*half,y:door.y-sign*dx*half}));
                shape(edges,null,"#0c6978",3,[],false);
                const waiting=project(approach);
                ctx.beginPath(); ctx.arc(waiting.x,waiting.y,4,0,Math.PI*2);
                ctx.fillStyle="#0c6978"; ctx.fill();
            }
        }
        for (const obj of plan.objects) {
            if (obj.kind==="area") continue;
            const pick=selected.has(obj.id);
            if (obj.kind === "wall") {
                for (const [a,b,door,clearance] of wallSegments(obj)) {
                    const points=footprint(obj,a,b);
                    if (view.is3D) {
                        const full=layer?.span ?? objectHeight(obj,plan.height ?? 3), bottom=door ? Math.min(clearance ?? 2.1,full) : 0;
                        if (fullWalls) extrude(obj,points,bottom,full*wallRise,FULL_WALLS,"#456b7680");
                        else if (!door) extrude(obj,points,0,Math.min(full,.34),CUTAWAY_WALLS);
                        if (door) shape(points.map(p=>project(p,.013)),"#a4d8cf","#468d82",1);
                    }
                    else drawObject(obj,points,door ? "#bce8da" : "#526a73",pick ? "#11836e" : door ? "#319681" : "#526a73",door ? 1.5 : 2,door ? [4,3] : []);
                }
            } else {
                const points=footprint(obj);
                const rack=obj.kind==="rack";
                if (view.is3D && rack) {
                    const steel=["#2a4354","#3a5669","#648298"];
                    const color=zoneColors.get(obj.zone) ?? "#4e6e7f";
                    const crate=["#a27344","#bd8c51","#d8ac72"];
                    const spec=rackSpec(obj);
                    const {length:span,width:depth,height:rise,levels}=spec;
                    const {pitch,post,cell,deck,dividers}=rackShelfLayout(spec);
                    const part=(x,y,length,width,bottom,top,palette)=>extrude(obj,
                        footprint({...obj,...local(obj,x,y),kind:"obstacle",length,width}),bottom,top,palette);
                    shape(points.map(p=>project({x:p.x+.08,y:p.y+.08},.004)),"#213d4b21");
                    if (scale<(layer ? 9 : 13) || (plan.objects.length>230 && scale<28)) {
                        extrude(obj,points,0,rise,["#4d6874","#617c89",pick ? "#008776" : color]);
                        continue;
                    }
                    const ends=[-1,1].map(sign=>sign*(span/2-post/2));
                    const sides=[-1,1].map(sign=>sign*(depth/2-post/2));
                    for (const x of ends) for (const y of sides) part(x,y,post,post,0,rise,steel);
                    for (let level=0;level<levels;level++) {
                        const z=level*pitch;
                        part(0,0,span-post,depth-post,z,z+deck,["#63715f",color,"#b9c3b8"]);
                        for (const y of sides) part(0,y,span-post,post,z,z+deck*1.2,[color,"#364e5c",color]);
                        for (const divider of dividers) part(divider.x,0,divider.length,divider.width,z+deck,
                            z+deck+divider.height,["#647b7f","#879e9e","#b5c6c1"]);
                        if (view.showInventory!==false) {
                            for (const {column} of rackTierGoods(obj,level+1)) {
                                part(-span/2+post/2+cell*(column-.5),0,cell*.78,(depth-post)*.73,
                                    z+deck,z+deck+pitch*(column%2 ? .54 : .46),crate);
                            }
                        }
                    }
                    for (const y of sides) part(0,y,span-post,post,rise-deck,rise,steel);
                    if ((obj.zone && focused(obj.zone)) || pick) {
                        shape(points.map(p=>project(p,.022)),null,pick ? "#008776" : color,2);
                    }
                    if (scale>51) labels.push([project(obj,rise+.08),obj.code,"#fff",color]);
                } else if (Object.hasOwn(EQUIPMENT,obj.kind)) {
                    const [length,width]=dimensions(obj), top=objectHeight(obj), {short}=EQUIPMENT[obj.kind];
                    if (view.is3D) {
                        const part=(x,y,l,w,low,high,palette)=>extrude(obj,
                            footprint({...obj,...local(obj,x,y),kind:"obstacle",length:l,width:w}),low,high,palette);
                        const palette=equipmentPalettes[obj.kind];
                        const deck=Math.min(.10,top*.35), leg=Math.min(.10,length*.18,width*.18);
                        for (const x of [-length*.39,length*.39]) for (const y of [-width*.35,width*.35]) {
                            part(x,y,leg,leg,0,top-deck,palette);
                        }
                        if (obj.kind==="conveyor" && scale>14) {
                            for (const y of [-width*.44,width*.44]) part(0,y,length,width*.12,top-deck,top,palette);
                            for (let i=0;i<12;i++) part(length*((i+.5)/12-.5),0,length/15,width*.77,
                                top-deck*.65,top,["#6a838d","#728c92","#c5d4d6"]);
                        } else extrude(obj,points,top-deck,top,palette);
                    } else {
                        drawObject(obj,points,"#c3d8d6",pick ? "#176f5b" : "#4d7279",pick ? 2.5 : 1.2);
                        if (obj.kind==="conveyor" && length*scale>32) {
                            const arrow=[[length*.21,-width*.25],[length*.38,0],[length*.21,width*.25]];
                            shape(arrow.map(([x,y])=>project(local(obj,x,y))),null,"#34646b",1.7,[],false);
                        }
                    }
                    if (!view.is3D && scale>16) labels.push([project(obj),short,"#244957","#f8fdfbf0"]);
                } else if (obj.parkingPower) {
                    drawObject(obj,points,obj.charging?"#53e5ae":"#d2efe4","#18775b",1.5);
                    if (!obj.charging) labels.push([project(obj,.04),"P⚡","#11674e","#ebfff6"]);
                } else if (obj.charger) {
                    drawObject(obj,points,"#b2edcf","#08735b",1.6);
                    if (view.is3D) {
                        const post=(length,width,low,top,colors)=>extrude(obj,
                            footprint({...obj,...local(obj,obj.length*.38,0),kind:"obstacle",length,width}),low,top,colors);
                        post(.15,.38,.02,.78,["#226054","#317566","#519580"]);
                        post(.18,.42,.78,.94,["#2c9776","#6ed597","#a1f2bc"]);
                    }
                    labels.push([project(obj,view.is3D ? 1.12:.02),"⚡ "+obj.charger.number,"#fff","#10644f"]);
                } else if (obj.kind==="robot") {
                    const {color,height}=robotBody(obj);
                    if (view.is3D) for (const [x,y,length,width,bottom,top,colors] of robotParts(obj)) {
                        const part=footprint({...obj,...local(obj,x,y),kind:"obstacle",length,width});
                        extrude(obj,part,bottom,top,colors);
                    } else drawObject(obj,points,color,"#203e47",2);
                    if (obj.code) labels.push([project(obj,view.is3D ? height+.19 : .02),obj.code,"#fff",color]);
                } else if (obj.wardKind==="cart") {
                    if(view.is3D)extrude(obj,points,0,obj.height,["#995214","#c77325","#ffa84c"]);
                    else drawObject(obj,points,"#ffa84c","#995214",2);
                } else if (obj.wardKind==="person") {
                    const coat=["#814065","#aa5287","#df88b7"];
                    if(view.is3D){
                        const part=(x,width,depth,z,h,palette)=>extrude(obj,footprint({
                            ...obj,...local(obj,x,0),length:width,width:depth}),z,z+h,palette);
                        for(const side of [-1,1]){
                            part(.11*side,.14,.2,0,.75,["#364355","#55617b","#75829b"]);
                            part(.24*side,.1,.17,.77,.52,coat);
                        }
                        part(0,.39,.25,.7,.65,coat);
                        part(0,.26,.25,1.35,.27,["#bf8769","#e2aa89","#ffd2aa"]);
                        part(0,.28,.27,1.62,.08,["#493745","#594151","#745565"]);
                    }else drawObject(obj,points,coat[1],coat[0],2);
                } else if (obj.wardKind==="bed" || obj.wardKind==="furniture") {
                    const bed=obj.wardKind==="bed";
                    const mark=obj.bedMark;
                    const palette=mark?.palette ?? (bed ? ["#598e93","#72a9ac","#b7d6ce"] : ["#8a7763","#a28b72","#bea587"]);
                    const bedEdge=mark ? palette[0] : "#52727b";
                    const pillowPalette=mark?.palette ?? ["#b1cccd","#c3ddda","#e5f1ed"];
                    const pillowEdge=mark ? palette[0] : "#86a6a8";
                    const pillow=bed ? {...obj,...local(obj,0,-obj.width*.30),
                        length:obj.length*.76,width:obj.width*.23} : null;
                    if (view.is3D) {
                        extrude(obj,points,0,objectHeight(obj),palette,bedEdge,mark ? 4 : .65);
                        if (pillow) extrude(obj,footprint(pillow),obj.height,obj.height+.09,
                            pillowPalette,pillowEdge);
                    } else {
                        drawObject(obj,points,palette[2],mark ? bedEdge : pick?"#146d59":palette[0],mark ? 4 : pick ? 2.5 : 1.2);
                        if (pillow) shape(footprint(pillow).map(p=>project(p)),pillowPalette[2],pillowEdge,1);
                    }
                    if (mark) {
                        const label=project(obj,view.is3D ? objectHeight(obj)+.02 : 0);
                        bedLabels.push([label,mark.label,"#fff",bedEdge,13]);
                    }
                } else if (obj.kind==="column") {
                    if (view.is3D) extrude(obj,points,0,objectHeight(obj,plan.height ?? 3),
                        ["#7f8f96","#9ba9ae","#c4d0d0"]);
                    else drawObject(obj,points,"#9ba9ae",pick ? "#168775" : "#546c75",pick ? 2.5 : 1.2);
                } else {
                    const color=zoneColors.get(obj.zone) ?? "#506d7d";
                    const stocked=rack && view.showInventory!==false && obj.state==="stocked";
                    const filled=rack ? stocked ? color : `${color}28` : "#d3e9f0";
                    const top=view.is3D ? objectHeight(obj) : 0;
                    const parkingLabel=view.parkingLabels?.[obj.id];
                    if (top>.03) extrude(obj,points,0,top,["#6293a1","#79abba",filled]);
                    else drawObject(obj,points,filled,pick ? "#146d59" : rack ? color : "#3b8295",pick ? 3 : 1.4,rack ? [] : [4,2]);
                    if (parkingLabel && (pick || scale>18)) labels.push([project(local(obj,0,dimensions(obj)[1]*.60),.03),
                        parkingLabel,"#fff",pick ? "#92510f" : "#3d6471"]);
                    if (!view.is3D && rack && rackColumns(obj)>1) {
                        const {cell,dividers}=rackShelfLayout(rackSpec(obj));
                        if (cell*scale>=10) for (const {x,width} of dividers) {
                            shape([-width/2,width/2].map(y=>project(local(obj,x,y))),null,stocked ? "#ffffff80" : `${color}80`,1,[],false);
                        }
                    }
                    if (scale>32 || (!rack && !parkingLabel && scale>13)) {
                        const label=[project(obj,top+.01),rack ? obj.code : "P",stocked ? "#fff" : "#30443b"];
                        if (view.is3D) labels.push(label);
                        else caption(...label);
                    }
                }
            }
        }
        if (view.is3D) {
            faces.sort((a,b)=>a.depth-b.depth);
            faces.forEach(face=>shape(face.polygon,face.color,face.edge,face.line));
            surfaces = surfaces.concat(faces);
        } else {
            for (const {code,rect} of zones) {
                const color=zoneColors.get(code);
                box(rect,code===activeZone || focused(code) ? `${color}22` : null,color,[6,4]);
            }
            for (const point of ends) {
                const p=project(point);
                ctx.beginPath(); ctx.arc(p.x,p.y,4,0,Math.PI*2); ctx.fillStyle="#9a47c9"; ctx.fill();
            }
            if (ghost?.type==="wall") shape([project(ghost.a),project(ghost.b)],null,"#188879",3,[5,4]);
            if (ghost?.type==="box") box(bounds([ghost.a,ghost.b]),"#52a48824","#188879",[6,4]);
            if (ghost?.type==="area") box(bounds([ghost.a,ghost.b]),"#5d8aa52c","#467384",[6,4]);
            if (ghost?.type==="measure") {
                const a=project(ghost.a), b=project(ghost.b);
                shape([a,b],null,"#a66b2f",2,[5,3]);
                for (const point of [a,b]) {
                    ctx.beginPath(); ctx.arc(point.x,point.y,3.5,0,Math.PI*2); ctx.fillStyle="#a66b2f"; ctx.fill();
                }
                labels.push([{x:(a.x+b.x)/2,y:(a.y+b.y)/2-12},`${distance(ghost.a,ghost.b).toFixed(2)} m`,"#fff","#875626"]);
            }
            if (ghost?.type==="array") {
                for (const obj of ghost.racks) shape(footprint(obj).map(p=>project(p)),
                    ghost.valid ? "#329b8642" : "#bf51464a",ghost.valid ? "#248773" : "#b8463e",1.4);
            }
            if (ghost?.type==="elevator") {
                const lift=ghost.lift;
                const line=ghost.valid ? "#226c79" : "#af493b";
                const fill=ghost.valid ? "#65b5c94d" : "#d178674d";
                shape(footprint(lift).map(p=>project(p)),fill,line,2);
                if (lift.stops.includes(plan.level)) {
                    shape(footprint(elevatorAccess(lift)).map(p=>project(p)),fill,line,1.5,[5,4]);
                    const {door,dx,dy}=elevatorPortal(lift), half=lift.door_width/2;
                    shape([-1,1].map(sign=>project({x:door.x+sign*dy*half,y:door.y-sign*dx*half})),null,line,4,[],false);
                }
            }
            if (ghost?.type==="floor") box(bounds([ghost.a,ghost.b]),"#c17c2624","#a86014",[6,4]);
            if (ghost?.type === "rejected-range") {
                box(ghost.rect, null, "#b43d32", [7, 5]);
                for (const obj of ghost.outside) {
                    shape(footprint(obj).map(p => project(p)), null, "#b43d32", 3);
                }
            }
        }
        for (const {code,rect} of zones) {
            const label=project({x:(rect.left+rect.right)/2,y:rect.top});
            if ((!layer && scale>13) || focused(code)) {
                const text = zoneLabels[code] ?? code;
                labels.push([{x:label.x,y:Math.max(9,label.y-10)},layer && focused(code) ? `${plan.level}F · ${text}` : text,
                    "#fff",zoneColors.get(code)]);
            }
        }
        if (layer) {
            const spot=project({x:0,y:plan.width},.4);
            labels.push([{x:spot.x+15,y:spot.y+6},`${plan.level}F`,
                stoppedHere ? "#30390d" : "#fff",stoppedHere ? stopYellow : "#274f58"]);
        }
        for (const label of labels) caption(...label);
        if (view.dispatchState && !view.dispatchState.stale) {
            const asMapPoint=([,x,y])=>view.dispatchState.metricCoordinates ? {x,y} : {x:x*.5+.25,y:y*.5+.25};
            for (const robot of view.dispatchState.robots) {
                let previous=robot.lift?.exit ?? robot.point;
                for (const [point,lift] of robot.path) {
                    if (!lift && previous[0]===plan.level && point[0]===plan.level) {
                        const segment=[previous,point].map(cell=>project(asMapPoint(cell),.035));
                        shape(segment,null,robot.job ? "#168050" : "#3c7fa2",2.5,[],false);
                    }
                    previous=point;
                }
            }
            for (const point of view.dispatchState.blocks) {
                if (point[0]!==plan.level) continue;
                const mark=footprint({...asMapPoint(point),kind:"obstacle",length:.43,width:.43,angle:45});
                shape(mark.map(cell=>project(cell,.045)),"#bf4d36","#fff",1.5);
            }
        }
        for (const scan of view.dispatchState?.scans ?? [view.dispatchState?.scan]) {
            if (scan?.level!==plan.level) continue;
            const height=view.is3D ? scan.height : 0;
            const origin=project(scan.origin,height);
            for (const beam of scan.beams) {
                const end=project(beam.end,height), hit=beam.kind!=="free";
                const color=!hit?"#116e9c":beam.kind==="solid"?"#c45d16":"#b83434";
                ctx.save();
                ctx.globalAlpha*=.30;
                shape([origin,end],null,color,hit?1.5:.85,[],false);
                ctx.restore();
                if (hit) {
                    ctx.beginPath();
                    ctx.arc(end.x,end.y,beam.kind==="solid"?1.15:1.8,0,2*Math.PI);
                    ctx.fillStyle=color+(beam.kind==="solid"?"88":"c0");
                    ctx.fill();
                }
            }
            ctx.beginPath();
            ctx.arc(origin.x,origin.y,3,0,2*Math.PI);
            ctx.fillStyle="#175f80";
            ctx.fill();
        }
        const markedRacks = view.locatedRack || view.batchRacks?.size || view.filteredRacks?.size
            ? plan.objects.filter(obj=>obj.kind==="rack" &&
                (obj.id===view.locatedRack || view.batchRacks?.has(obj.id) || view.filteredRacks?.has(obj.id))) : [];
        for (const located of markedRacks) {
            const top=view.is3D ? rackSpec(located).height + .03 : 0;
            const outline=footprint(located).map(point=>project(point,top));
            shape(outline,view.is3D ? "#ffc44d99" : "#ffc44d66","#fff8dc",7);
            shape(outline,null,"#a95404",3.5);
            const label=project(located,top);
            label.y=view.is3D ? Math.min(...outline.map(point=>point.y))-11 : label.y;
            caption(label,located.code,"#fff","#884407");
        }
        if (view.inboundSlots?.size) {
            const slotLabels=[];
            for (const rack of plan.objects) {
                const slots=view.inboundSlots.get(rack.id);
                if (!slots?.length) continue;
                const spec=rackSpec(rack);
                const {pitch,post,cell,deck}=rackShelfLayout(spec);
                const focus=view.inboundFocus?.rack===rack.id ? view.inboundFocus : null;
                const ordered=[...slots].sort((a,b)=>a.tier-b.tier || a.column-b.column);
                const seenColumns=new Set();
                for (const slot of ordered) {
                    const selectedSlot=focus?.wholeRack || (focus?.tier===slot.tier && focus.column===slot.column);
                    const center=local(rack,-spec.length/2+post/2+cell*(slot.column-.5),0);
                    const z=view.is3D ? (slot.tier-1)*pitch+deck+.018 : 0;
                    const outline=footprint({...center,kind:"obstacle",angle:rack.angle,length:cell*.94,width:(spec.width-post)*.92})
                        .map(point=>project(point,z));
                    if (view.is3D || (selectedSlot && !focus.wholeRack) || !seenColumns.has(slot.column)) {
                        const line=selectedSlot ? 3 : 2;
                        shape(outline,"#ffc44db3","#fff8dc",line+2);
                        shape(outline,null,"#a95404",line);
                        seenColumns.add(slot.column);
                    }
                    if ((selectedSlot && !focus.wholeRack) || slots.length===1) {
                        const label=project(center,z);
                        label.y=Math.min(...outline.map(point=>point.y))-9;
                        slotLabels.push([label,`${rack.code} · ${slot.code}`,"#fff","#884407"]);
                    }
                }
                if (focus?.wholeRack) {
                    const label=project(rack,view.is3D ? spec.height : 0);
                    label.y-=10;
                    slotLabels.push([label,`${rack.code} · 整架`,"#fff","#884407"]);
                }
            }
            for (const label of slotLabels) caption(...label);
        }
        for (const label of bedLabels) caption(...label);
        return ends.length;
    }
    function drawBuilding(floors, view, zoneLabels = {}, spread = 0, focusZone = null, selected = new Set()) {
        if (spread>0 && floors.length>1) {
            const duration=Math.min(2100,440*floors.length);
            const progress=expansionStart===null ? 1 : clamp((performance.now()-expansionStart)/duration,0,1);
            view={...view,walls:"full",wallBuildProgress:floors.length*progress};
            if (progress===1) expansionStart=null;
        }
        if (floors.length===1) return draw(floors[0],view,selected,null,focusZone,focusZone,zoneLabels);
        const layout={
            length:Math.max(...floors.map(floor=>floor.length)),
            width:Math.max(...floors.map(floor=>floor.width)),
            objects:[],
        };
        const floorHeight=floor=>floor.height ?? 3;
        const total=floors.reduce((sum,floor)=>sum+floorHeight(floor),0)+spread*(floors.length-1);
        const {project,scale}=camera(layout,view,total);
        const zoneColors = zonePalette(floors);
        surfaces=[];
        ctx.clearRect(0,0,width,height);
        let elevation=0;
        for (const [index,floor] of floors.entries()) {
            const fraction=clamp((view.wallBuildProgress ?? floors.length)-index,0,1);
            if (fraction===0) break;
            const rise=fraction*fraction*(3-2*fraction);
            const base=elevation;
            ctx.save();
            if (rise<1) ctx.globalAlpha=.38+.62*rise;
            draw(floor,view,selected,null,focusZone,focusZone,zoneLabels,
                {scale,rise,zoneColors,span:floorHeight(floor)+(index+1<floors.length?spread:0),
                 project:(p,z=0)=>project(p,base+z)});
            ctx.restore();
            elevation+=floorHeight(floor)+spread;
        }
    }
    function objectAt(x, y) {
        // Search from front to back in the same order used for painting.
        let visibleOutline;
        for (let index = surfaces.length - 1; index >= 0; index--) {
            const {obj, polygon, seeThrough} = surfaces[index];
            let inside = false;
            for (let i = 0; i < polygon.length; i++) {
                const a = polygon[i], b = polygon[(i + 1) % polygon.length];
                if ((a.y > y) !== (b.y > y) && x < a.x + (b.x - a.x) * (y - a.y) / (b.y - a.y)) {
                    inside = !inside;
                }
            }
            if (!inside) continue;
            if (!seeThrough) return obj;
            visibleOutline ??= obj;
        }
        return visibleOutline;
    }
    function drawSizeGrips(grips) {
        ctx.save();
        ctx.lineWidth=1.5;
        ctx.strokeStyle="#12695b";
        ctx.textAlign="center";
        ctx.textBaseline="middle";
        ctx.font="bold 11px sans-serif";
        for (const {x,y,height,portal} of grips) {
            ctx.fillStyle=height ? "#12695b" : portal ? "#167687" : "#fff";
            const half=height ? 8 : 4;
            if (portal) {
                ctx.beginPath();
                ctx.arc(x,y,5,0,Math.PI*2);
                ctx.fill();
                ctx.stroke();
            } else {
                ctx.fillRect(x-half,y-half,half*2,half*2);
                ctx.strokeRect(x-half,y-half,half*2,half*2);
            }
            if (height) {
                ctx.fillStyle="#fff";
                ctx.fillText("↕",x,y);
            }
        }
        ctx.restore();
    }
    return {resize,camera,draw,drawBuilding,expand,objectAt,drawSizeGrips};
}

return {createScene, resetView, beginOrbit, dragOrbit, wallBetween, AREA_STYLES, EQUIPMENT, dimensions, footprint, local, localCoordinates, objectHeight, rackShelfLayout, rackSpec, rackTierGoods, robotParts, wallSegments, wallSolids};
})();
