"use strict";
let historyRequest=0;
function historyGroups(n,available,names={}){
 if(n.solar)return [['Monthly production',['solar_daily_kwh'],'monthly'],['Daily production',['solar_daily_kwh']],
  ['Hourly power',['solar_hourly_kw'],'hourly'],['Solar power',['solar_power_kw']],['Today’s production',['solar_today_kwh']]]
  .filter(([,metrics,mode])=>available.includes(mode==='hourly'?'solar_power_kw':metrics[0]));
 const all=[['Temperatures',['temperature','target','supply','return','average_temperature']],['Electrical power',['power_kw']],['Phase currents',['current_l1','current_l2','current_l3']],['Battery',['battery']],['Online status',['online']],['Heating enabled',['power']],['Operating mode',['mode']]];
 if(n.id==='heat-pump')return [['Compressor activity',['44701']],['Hot-water temperature',['40014']],['Heating demand (degree-minutes)',['40941']]].map(([name,metrics])=>[name,metrics.filter(m=>available.includes(m))]).filter(g=>g[1].length);
 return all.map(([name,metrics])=>[name,metrics.filter(m=>available.includes(m))]).filter(g=>g[1].length);
}
function isRoomHistory(node,group){
 return Boolean(node.smartlife&&group?.[1].includes('temperature')&&!/^(outside|outdoor)( temperature)?$/i.test(node.name?.trim()));
}
async function openHistory(n){
 const dialog=$('#history-dialog'),controls=$('#history-controls'),chart=$('#history-chart');
 const request=++historyRequest;$('#history-title').textContent=n.name+' history';controls.replaceChildren();chart.replaceChildren(el('p',null,'Loading recorded measurements…'));
 $('#history-close').onclick=()=>{historyRequest++;dialog.close();};if(!dialog.open)dialog.showModal();
 try{
  const metadata=await requestJSON('/api/history?device='+encodeURIComponent(n.id));if(request!==historyRequest||!dialog.open)return;
  const groups=historyGroups(n,metadata.metrics,metadata.names).filter(g=>n.solar||isRoomHistory(n,g)||!metadata.variable_metrics||g[1].some(m=>metadata.variable_metrics.includes(m))),select=el('select'),range=el('select');
  select.setAttribute('aria-label','Measurement graph');range.setAttribute('aria-label','History time range');
  groups.forEach(([name],i)=>{const o=el('option',null,name);o.value=String(i);select.append(o);});
  const description=el('span');
  const outsideLabel=el('label','history-overlay');
  const outsideToggle=el('input');outsideToggle.type='checkbox';
  outsideLabel.append(outsideToggle,el('span',null,'Outside temperature'));
  const outsideStatus=el('span','history-note');outsideStatus.setAttribute('role','status');
  function updateRanges(){
   const group=groups[Number(select.value)||0],daily=group?.[1][0]==='solar_daily_kwh',hourly=group?.[2]==='hourly';
   const options=group?.[2]==='monthly'?[[8784,'Past year']]:daily?[[8784,'Past year'],[2160,'90 days'],[168,'7 days'],[0,'All history']]:
    hourly?[[168,'7 days'],[24,'24 hours']]:[[24,'24 hours'],[168,'7 days'],[2160,'90 days'],[0,'All history']];
   range.replaceChildren();
   for(const[value,name]of options){const o=el('option',null,name);o.value=String(value);range.append(o);}
   description.textContent=daily?'SOLARMAN totals for completed days':hourly?'Average of power samples in each hour':'Recorded measurements';
   outsideLabel.hidden=!isRoomHistory(n,group);
  }
  updateRanges();
  controls.append(select,range,outsideLabel,description,outsideStatus);
  let selection=0;
  let activeGraph;
  async function updateOverlay(){
   const graph=activeGraph;
   outsideStatus.textContent='';
   if(!graph?.room)return;
   if(!outsideToggle.checked){graph.chart.setOutside(null);return;}
   if(!graph.outside){
    outsideStatus.textContent='Loading outside readings…';
    graph.outside=requestJSON('/api/history?device=pump-outdoor&metrics=temperature&hours='+graph.hours);
   }
   try{
    const data=await graph.outside;
    if(activeGraph!==graph||request!==historyRequest||!dialog.open||!outsideToggle.checked)return;
    const readings=data.series[0];
    const overlap=readings?.points.filter(p=>Date.parse(p.at)>=graph.chart.start&&Date.parse(p.at)<=graph.chart.end);
    graph.chart.setOutside(overlap?.length?{...readings,points:overlap,label:'Outside temperature'}:null);
    outsideStatus.textContent=overlap?.length?'':'No outside readings in this period.';
   }catch{
    graph.outside=null;
    if(activeGraph===graph&&request===historyRequest&&dialog.open&&outsideToggle.checked){
     outsideToggle.checked=false;
     outsideStatus.textContent='Outside readings unavailable. Turn the overlay on to retry.';
    }
   }
  }
  async function drawHistory(){
   const version=++selection;activeGraph=null;outsideStatus.textContent='';chart.replaceChildren(el('p',null,'Loading graph…'));
   if(!groups.length){chart.replaceChildren(el('p',null,'No changing measurements have been recorded for this device yet.'));return;}
   const group=groups[Number(select.value)||0];
   try{const data=await requestJSON('/api/history?device='+encodeURIComponent(n.id)+'&metrics='+encodeURIComponent(group[1].join(','))+'&hours='+range.value);
    if(request!==historyRequest||version!==selection||!dialog.open)return;
    if(group[2]==='monthly')renderSolarMonths(chart,data.series[0].points);
    else{
     const room=isRoomHistory(n,group);
     const plot=renderHistoryChart(chart,prepareHistorySeries(data.series,data.window_start,metadata.names),group[0],room);
     if(plot){activeGraph={chart:plot,room,hours:range.value};await updateOverlay();}
    }
   }catch(error){if(request===historyRequest&&version===selection)chart.replaceChildren(el('p',null,'History unavailable: '+error.message));}
  }
  outsideToggle.onchange=()=>void updateOverlay();
  select.onchange=()=>{updateRanges();void drawHistory();};range.onchange=()=>void drawHistory();await drawHistory();
 }catch(error){if(request===historyRequest)chart.replaceChildren(el('p',null,'History unavailable: '+error.message));}
}
function renderSolarMonths(root,points){
 const months=new Map();
 for(const point of points){
  const key=point.at.slice(0,7),month=months.get(key)||{kwh:0,days:0};
  month.kwh+=point.value;month.days++;months.set(key,month);
 }
 root.replaceChildren();
 if(!months.size){root.append(el('p',null,'No production totals in this time range.'));return;}
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 svg.setAttribute('viewBox','0 0 800 330');
 svg.setAttribute('role','group');
 svg.setAttribute('aria-label','Monthly solar production in kilowatt-hours');
 function item(tag,attrs,content,parent=svg){
  const element=document.createElementNS(svg.namespaceURI,tag);
  for(const [key,value] of Object.entries(attrs))element.setAttribute(key,value);
  if(content!==undefined)element.textContent=content;
  parent.append(element);return element;
 }
 const peak=Math.max(1,...Array.from(months.values(),month=>month.kwh));
 const scale=10**Math.floor(Math.log10(peak/4));
 const tick=Math.max(1,Math.ceil(peak/(4*scale))*scale);
 const width=700/months.size,baseline=265;
 const y=value=>baseline-value/(tick*4)*220;
 item('text',{x:64,y:23},'kWh');
 for(let i=0;i<=4;i++){
  const value=i*tick,level=y(value);
  item('line',{x1:64,x2:764,y1:level,y2:level,stroke:'#dfe8e2'});
  item('text',{x:54,y:level+4,'text-anchor':'end'},value.toLocaleString());
 }
 Array.from(months).forEach(([key,month],index)=>{
  const date=new Date(key+'-01T12:00:00Z');
  const full=date.toLocaleDateString(undefined,{month:'long',year:'numeric',timeZone:'UTC'});
  const short=date.toLocaleDateString(undefined,{month:'short',year:'2-digit',timeZone:'UTC'});
  const value=month.kwh.toLocaleString(undefined,{maximumFractionDigits:2});
  const label=full+' · '+value+' kWh · '+month.days+(month.days===1?' day reported':' days reported');
  const daysInMonth=new Date(Date.UTC(date.getUTCFullYear(),date.getUTCMonth()+1,0)).getUTCDate();
  const incomplete=month.days<daysInMonth;
  const center=64+(index+.5)*width,top=y(month.kwh),barWidth=Math.min(76,width*.67);
  const group=item('g',{tabindex:0,role:'img','aria-label':label});
  item('title',{},label,group);
  item('rect',{x:center-barWidth/2,y:top,width:barWidth,height:baseline-top,rx:3,fill:incomplete?'#a97535':'#35795b'},undefined,group);
  item('text',{x:center,y:top-7,'text-anchor':'middle','font-size':11},value,group);
  item('text',{x:center,y:baseline+20,'text-anchor':'middle','font-size':11},short,group);
 });
 root.append(svg,el('p','history-note','Gold bars show months with fewer than all calendar days reported. Hover over a bar for its total and day count.'));
}
function prepareHistorySeries(series,windowStart,names={}){
 return series.map(s=>{
  const step=s.metric==='target'||['43008','43009','online','power','mode'].includes(s.metric);
  const baseline=step&&s.baseline?{...s.baseline,at:windowStart||s.baseline.at,anchor:true}:null;
  const source=[...(baseline?[baseline]:[]),...s.points],points=[];
  const intervalTotal=['solar_daily_kwh','solar_hourly_kw'].includes(s.metric);
  for(const p of source)if(intervalTotal||!points.length||JSON.stringify(p.value)!==JSON.stringify(points.at(-1).value))points.push(p);
  return {...s,points,step,constant:points.length<2,plot_until:step&&s.held_until?s.held_until:s.points.at(-1)?.at,label:names[s.metric]||s.metric.replaceAll('_',' ')};
 });
}
function historyZoomWindow(first,last,start,end,factor,anchor){
 const full=last-first,span=Math.min(full,Math.max(Math.min(full,300000),(end-start)*factor));
 const pivot=start+(end-start)*anchor;
 const left=Math.min(last-span,Math.max(first,pivot-span*anchor));
 return [left,left+span];
}
function renderHistoryChart(root,series,title,room=false){
 root.replaceChildren();
 if(!room&&series.every(s=>s.constant)){
  root.append(el('p',null,'No value changes in this period.'));
  for(const s of series)if(s.points.length)root.append(el('p','history-event',s.label+': '+s.points.at(-1).value+' '+(s.points.at(-1).unit||'')));
  return;
 }
 const numeric=s=>s.points.map(p=>({...p,time:Date.parse(p.at)}))
  .filter(p=>Number.isFinite(p.time)&&(Number.isFinite(p.value)||typeof p.value==='boolean'));
 const lines=series.map(s=>({...s,points:numeric(s)})).filter(s=>s.points.length);
 if(!lines.length){
  const rows=series.flatMap(s=>s.points.map(p=>({metric:s.metric,...p}))).sort((a,b)=>b.at.localeCompare(a.at)).slice(0,100);
  root.append(el('p',null,rows.length?'Recorded state changes':'No measurements recorded in this time range.'));
  for(const p of rows)root.append(el('p','history-event',new Date(p.at).toLocaleString()+' · '+p.metric+': '+String(p.value)));return;
 }
 const ns='http://www.w3.org/2000/svg',colors=['#bd754c','#4b85a4','#43916c','#9875ac','#a28b40'];
 const allTimes=lines.flatMap(s=>[...s.points.map(p=>p.time),Date.parse(s.plot_until)]).filter(Number.isFinite);
 const first=Math.min(...allTimes),last=Math.max(first+60000,...allTimes);
 let start=first,end=last,outside=null,visible=[],selected=-1;
 const left=65,top=35,bottom=275;
 let right=765;
 const x=t=>left+(t-start)/(end-start)*(right-left);
 const frame=el('div','history-plot');
 const svg=document.createElementNS(ns,'svg');
 svg.setAttribute('viewBox','0 0 800 310');
 svg.setAttribute('tabindex','0');
 svg.setAttribute('role','group');
 svg.setAttribute('aria-label',title+' history. Use arrow keys to inspect readings, plus and minus to zoom, and Home to reset zoom.');
 const tooltip=el('div','history-tooltip');
 tooltip.hidden=true;
 const legend=el('div','history-legend');
 const toolbar=el('div','history-zoom');
 function button(label,name,action){
  const control=el('button',null,label);
  control.type='button';
  control.setAttribute('aria-label',name);
  control.onclick=action;
  toolbar.append(control);
  return control;
 }
 const zoomIn=button('+','Zoom in on history',()=>zoom(.65));
 const zoomOut=button('−','Zoom out of history',()=>zoom(1/.65));
 const reset=button('Reset zoom','Reset zoom',resetZoom);
 toolbar.append(el('span','history-note','Scroll over the chart to zoom'));
 const announcement=el('span','history-screen-reader');
 announcement.setAttribute('aria-live','polite');
 const date=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',hour:'2-digit',minute:'2-digit'});
 let highlight;
 function item(tag,attrs,content,parent=svg){
  const element=document.createElementNS(ns,tag);
  for(const [key,value] of Object.entries(attrs))element.setAttribute(key,value);
  if(content!==undefined)element.textContent=content;
  parent.append(element);
  return element;
 }
 function scale(points){
  const values=points.map(p=>Number(p.value)),low=Math.min(...values),high=Math.max(...values);
  const padding=Math.max((high-low)*.1,1),min=low-padding,max=high+padding;
  return {min,max,y:v=>bottom-(v-min)/(max-min)*(bottom-top)};
 }
 const indoorScale=scale(lines.flatMap(s=>s.points));
 function clearReading(){
  selected=-1;
  tooltip.hidden=true;
  highlight?.setAttribute('visibility','hidden');
 }
 function draw(){
  clearReading();visible=[];svg.replaceChildren();legend.replaceChildren();
  right=outside?735:765;
  const outsideScale=outside?scale(outside.points):null;
  item('rect',{x:left,y:top,width:right-left,height:bottom-top,fill:'transparent'});
  if(outside){
   item('text',{x:left,y:18},'Room °C');
   item('text',{x:right,y:18,'text-anchor':'end',class:'history-outside-axis'},'Outside °C');
  }
  for(let i=0;i<=4;i++){
   const v=indoorScale.min+(indoorScale.max-indoorScale.min)*i/4,level=indoorScale.y(v);
   item('line',{x1:left,x2:right,y1:level,y2:level,stroke:'#dfe8e2'});
   item('text',{x:left-10,y:level+4,'text-anchor':'end'},v.toFixed(1));
   if(outsideScale){
    const value=outsideScale.min+(outsideScale.max-outsideScale.min)*i/4;
    item('text',{x:right+10,y:level+4,class:'history-outside-axis'},value.toFixed(1));
   }
  }
  const ticks=svg.clientWidth<530?2:4;
  for(let i=0;i<=ticks;i++){
   const t=start+(end-start)*i/ticks;
   item('text',{x:x(t),y:299,'text-anchor':i===0?'start':i===ticks?'end':'middle'},date.format(t));
  }
  const clipped=item('svg',{x:left,y:top,width:right-left,height:bottom-top,overflow:'hidden','pointer-events':'none'});
  const marks=item('g',{transform:`translate(${-left} ${-top})`},undefined,clipped);
  const displayed=outside?[...lines,outside]:lines;
  displayed.forEach((s,i)=>{
   const external=s===outside,color=external?'#476c87':colors[i%colors.length],axis=external?outsideScale:indoorScale;
   const coordinates=[];
   s.points.forEach((p,index)=>{
    const px=x(p.time),py=axis.y(Number(p.value));
    if(s.step&&index)coordinates.push([px,axis.y(Number(s.points[index-1].value))]);
    coordinates.push([px,py]);
   });
   if(Date.parse(s.plot_until)>s.points.at(-1).time)coordinates.push([x(Date.parse(s.plot_until)),coordinates.at(-1)[1]]);
   item('polyline',{points:coordinates.join(' '),fill:'none',stroke:color,'stroke-width':2,...(external?{'stroke-dasharray':'6 4'}:{})},undefined,marks);
   for(const p of s.points){
    if(p.anchor||p.time<start||p.time>end)continue;
    const px=x(p.time),py=axis.y(Number(p.value));
    item('circle',{cx:px,cy:py,r:external?2:3,fill:color},undefined,marks);
    visible.push({p,px,py,color,label:s.label});
   }
   const label=el('span',external?'history-outside-legend':null,s.label+' '+(s.points[0].unit||''));
   label.style.color=color;
   legend.append(label);
  });
  visible.sort((a,b)=>a.p.time-b.p.time);
  highlight=item('circle',{r:6,stroke:'#fff','stroke-width':2,visibility:'hidden','pointer-events':'none'});
  const full=start===first&&end===last;
  zoomIn.disabled=end-start<=300000;
  zoomOut.disabled=reset.disabled=full;
 }
 function zoom(factor,anchor=.5){
  const [from,to]=historyZoomWindow(first,last,start,end,factor,anchor);
  if(from===start&&to===end)return false;
  start=from;end=to;draw();
  return true;
 }
 function resetZoom(){start=first;end=last;draw();}
 function showReading(index,keyboard=false){
  const reading=visible[index];
  if(!reading){clearReading();return;}
  const {p,px,py,color,label}=reading;
  if(index!==selected){
   selected=index;
   for(const [key,value] of Object.entries({cx:px,cy:py,fill:color,visibility:'visible'}))highlight.setAttribute(key,value);
   const value=label+' · '+p.value+(p.unit?' '+p.unit:'');
   const collected='Collected '+new Date(p.at).toLocaleString();
   const reported=Number.isFinite(Date.parse(p.reported_at))&&Date.parse(p.reported_at)!==p.time?'Reported '+new Date(p.reported_at).toLocaleString():'';
   tooltip.replaceChildren(el('strong',null,value),el('span',null,collected));
   if(reported)tooltip.append(el('span',null,reported));
   if(keyboard)announcement.textContent=[value,collected,reported].filter(Boolean).join('. ');
   tooltip.hidden=false;
  }
  const bounds=frame.getBoundingClientRect(),matrix=svg.getScreenCTM();
  if(!matrix)return;
  const point=svg.createSVGPoint();point.x=px;point.y=py;
  const screen=point.matrixTransform(matrix);
  const xWithin=screen.x-bounds.left,yWithin=screen.y-bounds.top;
  tooltip.style.left=Math.max(4,Math.min(bounds.width-tooltip.offsetWidth-4,xWithin+12))+'px';
  const above=yWithin-tooltip.offsetHeight-10;
  tooltip.style.top=(above>=0?above:yWithin+10)+'px';
 }
 function pointer(event){
  const matrix=svg.getScreenCTM();
  if(!matrix)return null;
  const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;
  const p=point.matrixTransform(matrix.inverse());
  return p.x>=left&&p.x<=right&&p.y>=top&&p.y<=bottom?p:null;
 }
 svg.onpointermove=event=>{
  const p=pointer(event);
  if(!p){clearReading();return;}
  const radius=18*800/(svg.clientWidth||800);
  let closest=-1,best=radius**2;
  visible.forEach(({px,py},i)=>{
   const distance=(px-p.x)**2+(py-p.y)**2;
   if(distance<best){best=distance;closest=i;}
  });
  showReading(closest);
 };
 svg.onpointerleave=svg.onblur=clearReading;
 svg.addEventListener('wheel',event=>{
  const p=pointer(event);
  if(p&&event.deltaY&&zoom(event.deltaY<0?.75:1/.75,(p.x-left)/(right-left)))event.preventDefault();
 },{passive:false});
 svg.onkeydown=event=>{
  if(event.key==='ArrowLeft'||event.key==='ArrowRight'){
   const step=event.key==='ArrowLeft'?-1:1;
   const index=selected<0?(step>0?0:visible.length-1):selected+step;
   showReading(Math.max(0,Math.min(visible.length-1,index)),true);
  }else if(event.key==='+'||event.key==='=')zoom(.65);
  else if(event.key==='-')zoom(1/.65);
  else if(event.key==='Home')resetZoom();
  else return;
  event.preventDefault();
 };
 frame.append(svg,tooltip);
 root.append(toolbar,frame,legend,announcement,el('p','history-note','Dots show recorded readings. Targets hold until the last confirming read. Sensor report times may differ.'));
 draw();
 return {start:first,end:last,setOutside(s){
  outside=s?{...s,points:numeric(s)}:null;
  if(outside&&!outside.points.length)outside=null;
  draw();
 }};
}
