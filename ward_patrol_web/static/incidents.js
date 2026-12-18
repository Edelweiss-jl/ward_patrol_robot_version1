'use strict';
const issueStages={open:'待接单',handling:'处理中',resolved:'待复检',checking:'复检中',verified:'待归档',archived:'已归档'};
const issueActions={report:['上报异常','异常描述'],accept:['接单处理','处理计划'],resolve:['完成整改','整改措施'],
  dispatch:['发起复检'],pass:['复检通过','复检结论'],fail:['退回整改','退回原因'],archive:['归档异常']};
let issueDraft, issueVersion=0, archivedIssues=[], issueStamp='';

function issueDialog(action,item) {
  const [title,prompt]=issueActions[action];
  issueDraft={action,id:item?.id,revision:item?.revision,map_id:documentMap.id,version:documentMap.version};
  $('issueAction').textContent=title;
  $('issueContext').textContent=item ? item.label+' · '+item.history[0].note : documentMap.name;
  $('issueBedLabel').hidden=!!item;
  if (!item) options('issueBed',taskDestinations().map(bed=>[bed.id,bed.label]));
  $('issueActor').value='';
  $('issueNote').value='';
  $('issueNote').required=!!prompt;
  $('issueNoteLabel').hidden=!prompt;
  $('issuePrompt').textContent=prompt||'';
  $('issueError').textContent='';
  $('issueDialog').showModal();
}
$('issueCancel').onclick=()=>$('issueDialog').close();
$('reportIssue').onclick=()=>issueDialog('report');
$('reloadIssues').onclick=()=>refreshIssues();
$('issueForm').onsubmit=async event=>{
  event.preventDefault();
  $('issueSubmit').disabled=true;
  try {
    const item=await api('/api/incidents',{...issueDraft,bed:$('issueBed').value,
      actor:$('issueActor').value.trim(),note:$('issueNote').value.trim()});
    $('issueDialog').close();
    $('issueFeedback').textContent=item.label+' · '+issueStages[item.status];
    await refreshIssues();
    await loadTaskRecords();
  } catch(error) {
    ($('issueDialog').open?$('issueError'):$('issueFeedback')).textContent=error.message;
  } finally {$('issueSubmit').disabled=false;}
};
function renderIssues(items,archive) {
  const box=$(archive?'issueArchive':'openIssues');
  const opened=new Set([...box.querySelectorAll('details[open]')].map(d=>d.dataset.id));
  box.replaceChildren();
  if(!archive) $('incidentTitle').textContent='异常处理（'+items.length+'）';
  if(!items.length) box.append(workspaceElement('p','muted',archive?'没有匹配的归档记录。':'当前病区暂无待处理异常。'));
  for(const item of items) {
    const card=workspaceElement('article','issue-card');
    card.append(workspaceElement('span','issue-stage',issueStages[item.status]),workspaceElement('strong','',item.label),
      workspaceElement('p','',item.history[0].note));
    const details=workspaceElement('details'), list=workspaceElement('ol');
    details.dataset.id=item.id;
    details.open=opened.has(item.id);
    details.append(workspaceElement('summary','','处理记录 · '+item.history.length),list);
    for(const row of item.history) list.append(workspaceElement('li','',
      [formatTaskCreation(row.at),row.actor,row.action,row.note].filter(Boolean).join(' · ')));
    card.append(details);
    if(item.robot_id||item.patrol_id||archive) card.append(workspaceElement('p','muted',
      [item.map_id,item.patrol_id,item.robot_id].filter(Boolean).join(' · ')));
    const bar=workspaceElement('div','bar');
    if(item.status==='checking') card.append(workspaceElement('p','muted',item.check_id+' · '+
      (item.ready?'复检巡查已完成，请确认结果':item.error||'等待复检任务完成，请确保巡查已启动')));
    const steps={open:['accept'],handling:['resolve'],resolved:['dispatch'],checking:item.ready?['pass','fail']:['fail'],verified:['archive']};
    for(const action of steps[item.status]||[]) {
      const button=workspaceElement('button',action==='fail'?'':'primary',issueActions[action][0]);
      button.onclick=()=>issueDialog(action,item);
      bar.append(button);
    }
    if(archive) for(const [name,run] of [['原始回放',item.run_id],['复检回放',item.check_run]]) {
      if(!run) continue;
      const button=workspaceElement('button','',name);
      button.onclick=()=>openArchivedTaskRun(run).catch(error=>notice(error.message));
      bar.append(button);
    }
    card.append(bar);box.append(card);
  }
}
$('issueSearch').oninput=()=>{
  const q=$('issueSearch').value.trim().toLowerCase();
  renderIssues(archivedIssues.filter(item=>JSON.stringify(item).toLowerCase().includes(q)),true);
};
async function refreshIssues(archive=false) {
  if(!archive && (replay || !documentMap || !['tasks','monitor'].includes(workspaceView))) return;
  const version=++issueVersion;
  try {
    const items=await api('/api/incidents?'+(archive?'archived=1':'map_id='+encodeURIComponent(documentMap.id)));
    if(version!==issueVersion)return;
    if(archive){archivedIssues=items;$('issueSearch').oninput();}
    else renderIssues(items,false);
  } catch(error){$(archive?'issueArchive':'issueFeedback').textContent=error.message;}
}
function syncIssues() {
  if(!['tasks','monitor'].includes(workspaceView)||replay)return;
  const stamp=JSON.stringify([documentMap.id,state?.run_id,state?.ended,Math.floor((state?.elapsed||0)/10),
    state?.tasks?.map(t=>t.status)]);
  if(stamp!==issueStamp){issueStamp=stamp;refreshIssues();}
}
