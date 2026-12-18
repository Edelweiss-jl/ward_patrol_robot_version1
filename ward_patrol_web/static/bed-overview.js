'use strict';

(() => {
  const element = id => document.getElementById('bedOverview' + id);
  const dialog = element('');
  const entry = element('Entry');
  const mapPicker = element('Map');
  const metricKeys = ['occupied', 'pending', 'vacant'];
  const labels = {occupied:'已入住', pending:'已登记待入住', vacant:'空床'};
  const colors = {occupied:'#fc8986', pending:'#ffce79', vacant:'#5ce0b4'};
  const percent = new Intl.NumberFormat('zh-CN',{style:'percent',maximumFractionDigits:1});
  const clock = new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
  let ring, bars, resize, library, timer, request, snapshot, displayed, mapCatalog;
  let selection = '', ownsFullscreen = false;

  function loadCharts() {
    if (!library) {
      library = new Promise((resolve,reject) => {
        const script = document.createElement('script');
        script.src = '/vendor/echarts-6.0.0.min.js';
        script.onload = () => window.echarts?.version === '6.0.0'
          ? resolve(window.echarts) : reject(new Error('ECharts 版本加载失败'));
        script.onerror = () => reject(new Error('ECharts 资源加载失败'));
        document.head.append(script);
      }).catch(error => {
        library = undefined;
        throw error;
      });
    }
    return library;
  }

  function updateMapChoices() {
    if (mapCatalog === versions) return;
    mapCatalog = versions;
    const list = [...versions].sort((a,b) => Number(isHospitalTemplate(a)) - Number(isHospitalTemplate(b))
      || mapDisplayName(a).localeCompare(mapDisplayName(b),'zh-CN') || b.version - a.version);
    mapPicker.replaceChildren(new Option('选择病区或模板',''), ...list.map(map =>
      new Option(mapDisplayName(map) + ' · v' + map.version + (isHospitalTemplate(map) ? ' · 模板' : ''),mapVersionKey(map))));
    mapPicker.options[0].disabled = true;
    mapPicker.disabled = !list.length;
  }

  function selectedMap() {
    const current = replay ? runningMap : documentMap;
    const key = selection || (current?.version ? mapVersionKey(current) : '');
    return versions.find(map => mapVersionKey(map) === key);
  }

  function summarize(map, beds) {
    const counts = {occupied:0,pending:0,vacant:0};
    const levels = new Map((map?.floors ?? []).map(floor => [
      floor.id,{id:floor.id,name:floor.name || floor.id,total:0,...counts}
    ]));
    for (const bed of beds ?? []) {
      const level = levels.get(bed.floor_id);
      if (!level || !Object.hasOwn(counts,bed.status)) continue;
      counts[bed.status]++;
      level[bed.status]++;
      level.total++;
    }
    return {counts,floors:[...levels.values()],total:Object.values(counts).reduce((total,count) => total + count,0)};
  }

  const escape = value => String(value).replace(/[&<>"']/g,character =>
    ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[character]);
  const baseOptions = () => ({
    backgroundColor:"transparent", animation:!reducedMotion.matches, animationDuration:650, animationDurationUpdate:420,
    animationEasingUpdate:'cubicOut', textStyle:{fontFamily:'Segoe UI, sans-serif',color:'#adc6da'}
  });
  const tooltipStyle = {
    renderMode:'html', confine:true, transitionDuration:0.12,
    backgroundColor:'#172f44', borderColor:'#466881', textStyle:{color:'#eef8ff'}
  };

  function renderCharts({counts,floors,total}) {
    if (!ring || !bars) return;
    ring.setOption({
      ...baseOptions(),
      tooltip:{...tooltipStyle,trigger:'item',formatter:({name,value}) =>
        '<strong>' + escape(name) + '</strong><br>' + value + ' 张 · 占全部床位 ' + percent.format(value / total)},
      series:[{id:'occupancy',type:'pie',radius:['61%','83%'],stillShowZeroSum:false,
        emptyCircleStyle:{color:'#253d52'},label:{show:false},itemStyle:{borderColor:'#0e2234',borderWidth:3,borderRadius:7},
        emphasis:{scale:true,scaleSize:9},
        data:metricKeys.map(key => ({id:key,name:labels[key],value:counts[key],itemStyle:{color:colors[key]}}))}]
    });
    bars.setOption({
      ...baseOptions(),
      grid:{top:18,bottom:32,left:10,right:14,containLabel:true},
      xAxis:{type:'value',minInterval:1,min:0,axisLabel:{color:'#adc6da'},splitLine:{lineStyle:{color:'#244158'}}},
      yAxis:{type:'category',inverse:true,data:floors.map(floor=>floor.name),axisTick:{show:false},
        axisLine:{show:false},axisLabel:{color:'#ccdfef',width:115,overflow:'truncate'}},
      dataZoom:floors.length>7 ? [{type:'inside',yAxisIndex:0,startValue:0,endValue:6,zoomOnMouseWheel:false,moveOnMouseWheel:true}] : [],
      tooltip:{...tooltipStyle,trigger:'axis',axisPointer:{type:'shadow',shadowStyle:{color:'#34638644'}},
        formatter:items => {
          const floor = floors[items[0]?.dataIndex];
          if (!floor) return '';
          return '<strong>' + escape(floor.name) + ' · ' + floor.total + ' 张</strong><br>' +
            metricKeys.map((key,index) => (items[index]?.marker ?? '') + labels[key] + ' ' + floor[key] + ' 张').join('<br>');
        }},
      series:metricKeys.map(key=>({id:key,name:labels[key],type:'bar',stack:'bed-status',barMaxWidth:28,
        emphasis:{focus:'series'},itemStyle:{color:colors[key]},data:floors.map(floor=>({id:floor.id,value:floor[key]}))}))
    },{replaceMerge:['dataZoom']});
  }

  function render(map,beds) {
    const data = summarize(map,beds);
    const stamp = JSON.stringify([map?.id,map?.version,beds !== null,data]);
    if (displayed === stamp) return;
    displayed = stamp;
    const {counts,floors,total} = data;
    const rate = total ? percent.format(counts.occupied/total) : '—';
    element('Total').textContent = beds ? total : '—';
    for (const key of metricKeys) {
      element(key[0].toUpperCase()+key.slice(1)).textContent = beds ? counts[key] : '—';
    }
    element('Rate').textContent = element('ChartRate').textContent = rate;
    element('Floors').replaceChildren(...floors.map(floor => {
      const row = document.createElement('tr');
      const name = document.createElement('th');
      name.scope = 'row';
      name.textContent = floor.name;
      row.append(name);
      for (const count of [floor.total,...metricKeys.map(key=>floor[key])]) row.insertCell().textContent = beds ? count : '—';
      return row;
    }));
    renderCharts(data);
  }

  async function refresh() {
    if (!dialog.open || document.hidden) return;
    updateMapChoices();
    const map = selectedMap();
    mapPicker.value = map ? mapVersionKey(map) : '';
    if (!map) {
      request = null;
      element('Scope').textContent = '请选择病区地图';
      element('Link').href = '/beds';
      element('Status').textContent = '请选择已保存的病区地图，或选择模板预览。';
      element('Updated').textContent = '';
      render(null,null);
      return;
    }
    const key = mapVersionKey(map);
    if (request?.key === key) return;
    const current = {key};
    request = current;
    const query = new URLSearchParams({map_id:map.id,version:map.version});
    element('Link').href = '/beds?' + query;
    element('Scope').textContent = mapDisplayName(map) + ' · 全部楼层' + (isHospitalTemplate(map) ? ' · 模板' : '');
    const cached = snapshot?.key === key ? snapshot.beds : null;
    render(map,cached);
    if (!cached) {
      element('Status').textContent = '正在读取床位状态…';
      element('Updated').textContent = '';
    }
    query.set('summary','1');
    try {
      const beds = await api('/api/bed-census?' + query,undefined,{cache:'no-store'});
      if (request !== current || !dialog.open) return;
      snapshot = {key,beds};
      render(map,beds);
      element('Status').textContent = beds.length ? '' : '当前地图没有床位。';
      element('Updated').textContent = '最近更新 ' + clock.format(Date.now());
    } catch {
      if (request === current && dialog.open) element('Status').textContent = cached
        ? '暂时无法刷新，显示最近一次数据。' : '床位数据暂不可用。';
    } finally {
      if (request === current) request = null;
    }
  }

  entry.addEventListener('click',async () => {
    if (dialog.open) return;
    dialog.showModal();
    element('Fullscreen').hidden = !document.fullscreenEnabled;
    element('FullscreenStatus').hidden = true;
    element('ChartStatus').hidden = true;
    displayed = null;
    void refresh();
    timer = window.setInterval(() => void refresh(),5000);
    try {
      const echarts = await loadCharts();
      if (!dialog.open || ring) return;
      ring = echarts.init(element('RingChart'));
      bars = echarts.init(element('FloorChart'));
      resize = new ResizeObserver(() => {
        for (const chart of [ring,bars]) {
          if (!chart) continue;
          chart.dispatchAction({type:'hideTip'});
          chart.resize();
        }
      });
      resize.observe(element('RingChart'));
      resize.observe(element('FloorChart'));
      displayed = null;
      const map = selectedMap();
      render(map,map && snapshot?.key === mapVersionKey(map) ? snapshot.beds : null);
    } catch {
      if (dialog.open) element('ChartStatus').hidden = false;
    }
  });
  mapPicker.addEventListener('change',() => {selection = mapPicker.value;void refresh();});
  document.addEventListener('visibilitychange',() => void refresh());
  element('Return').addEventListener('click',() => dialog.close());
  dialog.addEventListener('close',() => {
    window.clearInterval(timer);
    request = null;
    resize?.disconnect();
    ring?.dispose();
    bars?.dispose();
    ring = bars = null;
    if (ownsFullscreen && document.fullscreenElement) void document.exitFullscreen().catch(()=>{});
    entry.focus();
  });
  element('Fullscreen').addEventListener('click',async () => {
    const status = element('FullscreenStatus');
    status.hidden = true;
    try {
      if (ownsFullscreen && document.fullscreenElement) await document.exitFullscreen();
      else if (!document.fullscreenElement) {
        await document.documentElement.requestFullscreen();
        ownsFullscreen = true;
        element('Fullscreen').textContent = '退出全屏';
      }
    } catch {
      status.textContent = '暂时无法切换全屏。';
      status.hidden = false;
    }
  });
  document.addEventListener('fullscreenchange',() => {
    if (!document.fullscreenElement) {
      ownsFullscreen = false;
      element('Fullscreen').textContent = '全屏显示';
    }
  });
})();
