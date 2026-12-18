'use strict';

const vitalsAppearance = new Map([
  ['normal', {label:'正常', color:'#12a15a'}],
  ['observe', {label:'低分观察', color:'#947318'}],
  ['unassessed', {label:'未评估', color:'#627384'}],
  ['warning', {label:'告警', color:'#b8860b'}],
  ['critical', {label:'危急', color:'#b00511'}],
  ['vacant', {label:'空床位', color:'#536678'}],
  ['unrecorded', {label:'入住未登记', color:'#665a78'}],
  ['pending', {label:'已登记待入住', color:'#947318'}],
]);

const vitalsBedPalettes = new Map([
  ['normal', ['#087043','#0c884d','#16b765']],
  ['observe', ['#946605','#ac780a','#f0bc30']],
  ['warning', ['#946605','#ac780a','#f0bc30']],
  ['critical', ['#901525','#b91b2d','#e53945']],
]);

function latestConfirmedVitals(snapshot) {
  const latest = new Map();
  const revisions = snapshot.bed_revisions || {};
  for (const {request, accepted, result} of Object.values(snapshot.samples || {})) {
    if (!accepted || !request || !result?.verdict?.status) continue;
    const {bed_id, seq, profile} = request;
    if (Object.hasOwn(revisions,bed_id) && (profile?.revision ?? null) !== revisions[bed_id]) continue;
    if (!latest.has(bed_id) || latest.get(bed_id).seq < seq) {
      latest.set(bed_id,{seq,status:result.verdict.status});
    }
  }
  return latest;
}

function formatVitalMeasurements(vitals) {
  const {heart_rate, spo2, systolic_bp, diastolic_bp, respiratory_rate, temperature} = vitals || {};
  return [
    heart_rate==null ? '' : '心率 '+heart_rate+' bpm',
    spo2==null ? '' : '血氧 '+spo2+'%',
    systolic_bp==null && diastolic_bp==null ? '' : '血压 '+(systolic_bp ?? '—')+'/'+(diastolic_bp ?? '—')+' mmHg',
    respiratory_rate==null ? '' : '呼吸 '+respiratory_rate+' 次/分',
    temperature==null ? '' : '体温 '+temperature+' ℃',
  ].filter(Boolean).join(' · ');
}

function renderVitalsEventLog(output, events, formatEvent, bedLabel) {
  const lines = events.map(event=>{
    if (event.event!=='vitals_received') return {text:formatEvent(event)};
    const {bed_id, verdict, vitals} = event.payload || {};
    const status = verdict?.status;
    const level = vitalsAppearance.get(status);
    const color = ['normal','observe','warning','critical'].includes(status) ? status : '';
    const text = [event.event_id,'步'+event.step,'体征已记录',level?.label,
      bedLabel?.(bed_id) || bed_id,event.robot_id,event.task_id,formatVitalMeasurements(vitals)]
      .filter(Boolean).join(' · ');
    return {text,color};
  });
  if (output.textContent === lines.map(line=>line.text).join('\n')) return;
  const fragment = document.createDocumentFragment();
  for (const [index,line] of lines.entries()) {
    if (index) fragment.append('\n');
    if (!line.color) {
      fragment.append(line.text);
      continue;
    }
    const item = document.createElement('span');
    item.className = 'vitals-event vitals-event-' + line.color;
    item.textContent = line.text;
    fragment.append(item);
  }
  output.replaceChildren(fragment);
}
