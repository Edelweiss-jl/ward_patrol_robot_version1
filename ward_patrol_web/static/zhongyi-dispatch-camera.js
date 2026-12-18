// Camera panel adapted from zhongyi/static/dispatch_camera.js.
(() => {
const {createWalkRenderer}=ZhongyiWalk;
const clamp=(value,min,max)=>Math.max(min,Math.min(max,value));
const rad=degrees=>degrees*Math.PI/180;
function createDispatchCamera(panel, floors, redraw) {
    const picker = panel.querySelector("select");
    const screen = panel.querySelector("canvas");
    const message = panel.querySelector(".dispatch-camera-message");
    const status = panel.querySelector(".dispatch-camera-status");
    const controls = panel.querySelector(".dispatch-camera-controls");
    const yaw = controls.querySelector("[name=yaw]");
    const pitch = controls.querySelector("[name=pitch]");
    const reset = controls.querySelector("button");
    let renderer, failure, floorSignature, robotSignature, drag;
    new ResizeObserver(redraw).observe(screen);
    function centerView() {
        yaw.value = pitch.value = "0";
        redraw();
    }
    picker.addEventListener("change", centerView);
    reset.addEventListener("click", centerView);
    controls.addEventListener("input", redraw);
    screen.addEventListener("pointerdown", event => {
        if (!event.isPrimary || event.button !== 0) return;
        drag = {id:event.pointerId, x:event.clientX, y:event.clientY, yaw:Number(yaw.value), pitch:Number(pitch.value)};
        screen.setPointerCapture(event.pointerId);
    });
    screen.addEventListener("pointermove", event => {
        if (drag?.id !== event.pointerId) return;
        yaw.value = String(clamp(Math.round(drag.yaw+(event.clientX-drag.x)*.28), Number(yaw.min), Number(yaw.max)));
        pitch.value = String(clamp(Math.round(drag.pitch+(drag.y-event.clientY)*.28), Number(pitch.min), Number(pitch.max)));
        redraw();
    });
    screen.addEventListener("lostpointercapture", () => { drag = null; });
    screen.addEventListener("webglcontextlost", event => {
        event.preventDefault();
        failure = "三维画面正在恢复。";
        redraw();
    });
    screen.addEventListener("webglcontextrestored", () => {
        renderer = failure = floorSignature = robotSignature = undefined;
        redraw();
    });

    function show(text) {
        if (screen.hidden !== Boolean(text)) screen.hidden = Boolean(text);
        if (controls.hidden !== Boolean(text)) controls.hidden = Boolean(text);
        if (message.hidden !== !text) message.hidden = !text;
        if (message.textContent !== text) message.textContent = text;
    }

    function sync(snapshot) {
        const choices = snapshot.robots.map(robot => robot.id);
        if (choices.join() !== [...picker.options].slice(1).map(option => option.value).join()) {
            const selected = picker.value;
            picker.replaceChildren(new Option("请选择机器人", ""), ...choices.map(id => new Option(id, id)));
            if (choices.includes(selected)) picker.value = selected;
        }
        picker.disabled = !choices.length;
    }

    function draw(snapshot, robots) {
        const robot = snapshot?.robots.find(item => item.id === picker.value);
        if (!robot) {
            if (status.textContent) status.textContent = "";
            show(snapshot?.stale ? "地图更新后可查看机器人视角。"
                : picker.disabled ? panel.dataset.emptyMessage : "选择机器人后查看实时仿真视角。");
            return;
        }
        const level = robot.point[0];
        const height = .55;
        const description = `${robot.lift ? `前往 ${robot.lift.exit[0]}F` : `${level}F`} · 视角 ${height.toFixed(2)} m · ${robot.status}`;
        if (status.textContent !== description) status.textContent = description;
        if (robot.lift) {
            show(robot.status === "电梯故障等待" ? "机器人在电梯内等待恢复。" : "机器人正在乘梯，到站后继续跟随。");
            return;
        }
        const floor = floors().find(item => item.level === level);
        const viewer = robots.find(item => item.id === robot.id);
        if (!floor || !viewer) { show("正在加载当前楼层。"); return; }
        if (failure) { show(failure); return; }
        show("");
        try {
            renderer ??= createWalkRenderer(screen);
            const blocks = snapshot.blocks.filter(object => object.level === level);
            const bedMarks = floor.objects.filter(item=>item.bedMark).map(item=>[item.id,item.bedMark.label]);
            const signature = JSON.stringify([snapshot.mapKey,level,bedMarks]);
            if (signature !== floorSignature) {
                renderer.load({...floor, objects:floor.objects.filter(item => item.kind!=="robot")},true);
                floorSignature = signature;
                robotSignature = undefined;
            }
            const others = robots.filter(item => item.floor === level && item.id !== robot.id);
            const movable = [...others, ...blocks];
            const positions = JSON.stringify(movable);
            if (positions !== robotSignature) {
                renderer.setRobots(movable);
                robotSignature = positions;
            }
            renderer.draw({x:viewer.x,y:viewer.y,yaw:viewer.yaw+rad(Number(yaw.value)),height,pitch:rad(Number(pitch.value))});
        } catch (error) {
            failure = error.message;
            show(failure);
        }
    }

    return {sync,draw};
}

const panel = $('wardDispatchCamera');
let cachedMap, cachedMarks, plans = [];
function redraw() {
    if (document.body.dataset.workspaceView !== 'monitor') return;
    const current = documentMap && matchesCurrentMapRun() && !replay && workspaceConnected!==false && !state?.error;
    const confirmed = current ? latestConfirmedVitals(state) : null;
    const marks = JSON.stringify(Array.from(confirmed || [], ([id,result])=>[id,result.status]));
    if (documentMap && (cachedMap !== documentMap || cachedMarks !== marks)) {
        cachedMap = documentMap;
        cachedMarks = marks;
        plans = wardSceneFloors(documentMap,undefined,null,confirmed);
    }
    const robots = [], positions = [], blocks = [];
    if (current) {
        const levels = new Map(documentMap.floors.map((floor,index)=>[floor.id,index+1]));
        const addObstacle = (item, x, y, length, width, height, angle) => {
            const level=levels.get(item.floor_id);
            const floor=plans[level-1];
            if (!floor || ![x,y,length,width,height,angle].every(Number.isFinite)) return;
            blocks.push({id:item.id,level,kind:'obstacle',wardKind:item.kind==='person'?'person':'runtime-obstacle',
                x:x+floor.length/2,y:floor.width/2-y,length,width,height,angle:-angle});
        };
        for (const item of state.dynamic_obstacles ?? []) {
            addObstacle(item,...item.xy,...item.size,0);
        }
        for (const item of state.road_closures ?? []) {
            addObstacle(item,item.x,item.y,item.width,item.height,.08,item.rotation||0);
        }
        for (const item of state.robots ?? []) {
            const level = levels.get(item.floor_id);
            const floor = plans[level-1];
            if (!floor || !Array.isArray(item.xy)) continue;
            const [x,y]=item.xy;
            const viewer = {id:item.id,floor:level,x:x+floor.length/2,y:floor.width/2-y,
                yaw:-(item.yaw||0),kind:'robot',robot_type:'monitor',robotBody:wardRobotBody(item),angle:-(item.yaw||0)*180/Math.PI};
            positions.push(viewer);
            const riding=['riding_elevator','waiting_elevator_exit'].includes(item.status);
            const lift=(state.elevators||[]).find(candidate=>candidate.id===item.elevator_id);
            robots.push({id:item.id,point:[level,viewer.x,viewer.y],type:'monitor',status:item.status,
                lift:riding?{exit:[levels.get(lift?.destination_floor_id)||level]}:null});
        }
    }
    const snapshot={robots,blocks,stale:!current,mapKey:documentMap?.id+':'+documentMap?.version};
    camera.sync(snapshot);
    camera.draw(snapshot,positions);
}
const camera=createDispatchCamera(panel,()=>plans,redraw);
window.renderWardDispatchCamera=redraw;
})();
