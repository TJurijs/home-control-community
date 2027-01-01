"use strict";
const pumpDrafts=new Map();
const curvePins = new Map();
let curveTouchActive = false;
let redrawAfterCurveTouch = false;

function outdoorForSupply(temperature, supply) {
 let warm = 30;
 let cold = -40;
 if (supply < temperature(warm) || supply > temperature(cold)) return null;
 // On a flat section, show the warmest outdoor temperature that reaches the target.
 for (let i = 0; i < 24; i++) {
  const middle = (warm + cold) / 2;
  if (temperature(middle) >= supply) cold = middle;
  else warm = middle;
 }
 return cold;
}
function curveGraph(n, preview=false){
 const ns='http://www.w3.org/2000/svg',svg=document.createElementNS(ns,'svg');svg.setAttribute('viewBox','0 0 220 149');svg.setAttribute('class','pump-graph');svg.setAttribute('role','img');svg.setAttribute('tabindex','0');svg.setAttribute('aria-label',n.name+' estimated heating curve. Click either axis to pin a temperature. Use arrow keys to explore, Enter to pin outdoor temperature, Shift+Enter to pin supply, and Delete to clear pins.');
 function item(tag,attrs,text,parent=svg){const e=document.createElementNS(ns,tag);for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);if(text!==undefined)e.textContent=text;parent.append(e);return e}
 const outside=n.curve_outside?.value??n.outside?.value,currentTarget=n.target?.value;
 const model=n.curve_model,targets=[...(model?.points||[]).map(p=>p.target)];
 if(Number.isFinite(currentTarget))targets.push(currentTarget);
 const low=Math.min(15,...targets),high=Math.max(65,...targets),x=t=>31+(30-t)/70*175,y=t=>92-(t-low)/(high-low)*78;
 for(const t of [30,20,0,-20,-40]){item('line',{x1:x(t),y1:14,x2:x(t),y2:92,class:'graph-grid'});item('text',{x:x(t),y:106,'text-anchor':'middle'},t+'°')}
 for(const t of [20,40,60]){item('line',{x1:31,y1:y(t),x2:206,y2:y(t),class:'graph-grid'});item('text',{x:25,y:y(t)+3,'text-anchor':'end'},t+'°')}
 item('text',{x:31,y:9,class:'graph-axis-title'},'Supply °C');item('text',{x:120,y:118,'text-anchor':'middle',class:'graph-axis-title'},'Outdoor °C');
 const slope=Number((preview?pumpDrafts.get(n.id+'slope'):undefined)??n.settings.slope.value),offset=Number((preview?pumpDrafts.get(n.id+'offset'):undefined)??n.settings.offset.value);
 const canEstimate=model?.available&&slope>0&&slope<=15&&Number.isFinite(offset);
 const profile=model?.profiles?.[slope];
 function temperature(t){
  if(!canEstimate)return null;
  const correction=slope===n.settings.slope.value&&offset===n.settings.offset.value?model.correction:0;
  let target;
  if(profile){
   const index=Math.max(0,Math.min(70,30-t));
   const left=Math.floor(index);
   const right=Math.min(70,left+1);
   const base=profile[left]+(index-left)*(profile[right]-profile[left]);
   target=base+model.offset_gain*(offset-model.reference_offset);
  }else{
   const knots=model.factor_knots;
   let a=knots[0],b=knots.at(-1);
   for(let i=0;i<knots.length-1;i++){
    if(t>=knots[i][0]&&t<=knots[i+1][0]){
     a=knots[i];
     b=knots[i+1];
     break;
    }
   }
   const factor=a[1]+(t-a[0])/(b[0]-a[0])*(b[1]-a[1]);
   target=model.base+slope*factor+model.offset_gain*offset;
  }
  return Math.min(model.maximum,Math.max(model.minimum,target+correction));
 }
 if(canEstimate){const curve=[];for(let t=30;t>=-40;t--)curve.push((curve.length?'L':'M')+x(t).toFixed(2)+' '+y(temperature(t)).toFixed(2));item('path',{d:curve.join(' '),class:'estimated-curve'})}
 if(Number.isFinite(outside)&&outside>=-40&&outside<=30&&Number.isFinite(currentTarget)){
  const dot=item('circle',{cx:x(outside),cy:y(currentTarget),r:4,class:'graph-point'});
  item('title',{},'Latest reported target '+degrees(currentTarget)+' at '+degrees(outside)+' '+(n.curve_outside?.value!=null?'average outdoor':'outdoor')+'. Readings may have different report times.',dot);
 }
 const pins = curvePins.get(n.id) || {};
 const pinLayer = item('g', {class:'curve-pins','pointer-events':'none'});
 function renderPins() {
  pinLayer.replaceChildren();
  const format = value => value == null ? 'out of range' : degrees(Math.round(value * 10) / 10);
  if (!pins.outdoor && !pins.supply) {
   item('text',{x:120,y:134,'text-anchor':'middle',class:'curve-pin-hint'},'Click either axis to pin a value',pinLayer);
   return;
  }
  for (const [axis, row] of [['outdoor',132],['supply',144]]) {
   const pin = pins[axis];
   if (!pin) continue;
   const isOutdoor = axis === 'outdoor';
   const projected = canEstimate ? (isOutdoor ? temperature(pin.value) : outdoorForSupply(temperature,pin.value)) : null;
   const px = isOutdoor ? x(pin.value) : 31;
   const py = isOutdoor ? 92 : y(pin.value);
   const group = item('g',{class:'curve-pin '+axis},undefined,pinLayer);
   item('line',isOutdoor?{x1:px,x2:px,y1:14,y2:92}:{x1:31,x2:206,y1:py,y2:py},undefined,group);
   for (const [value, marker] of [[pin.baseline,'baseline'],[projected,'projected']]) {
    if (value == null) continue;
    item('circle',{cx:isOutdoor?px:x(value),cy:isOutdoor?y(value):py,r:marker==='baseline'?4.5:2.7,class:marker},undefined,group);
   }
   const removeLabel = 'Remove '+axis+' pin at '+format(pin.value);
   const remove = item('g',{transform:'translate('+px+' '+py+')',class:'curve-pin-remove',role:'button',tabindex:0,'aria-label':removeLabel},undefined,group);
   item('title',{},removeLabel,remove);
   item('circle',{r:10,class:'curve-pin-hit'},undefined,remove);
   item('circle',{r:6.5,class:'curve-pin-badge'},undefined,remove);
   item('path',{d:'M-2.2 -2.2l4.4 4.4m0-4.4l-4.4 4.4'},undefined,remove);
   function clearPin(event) {
    event.stopPropagation();
    delete pins[axis];
    renderPins();
   }
   remove.onclick=clearPin;
   remove.onkeydown=event=>{
    event.stopPropagation();
    if(event.key==='Enter'||event.key===' '){
     event.preventDefault();
     clearPin(event);
     svg.focus();
    }
   };
   item('text',{x:31,y:row},(isOutdoor?'Outside ':'Supply ')+format(pin.value)+': '+format(pin.baseline)+' → '+(canEstimate?format(projected):'unavailable'),group);
  }
 }
 function pinAxis(axis, value, toggle=true) {
  const rounded = Math.round(value * 10) / 10;
  if (toggle && pins[axis]?.value === rounded) delete pins[axis];
  else pins[axis] = {value:rounded,baseline:axis==='outdoor'?temperature(rounded):outdoorForSupply(temperature,rounded)};
  curvePins.set(n.id,pins);
  renderPins();
 }
 renderPins();
 let selectedOutside=Number.isFinite(outside)?outside:0;
 if(canEstimate){
  const overlay=item('g',{class:'curve-hover',display:'none','pointer-events':'none'}),vertical=item('line',{class:'curve-crosshair'},undefined,overlay),horizontal=item('line',{class:'curve-crosshair'},undefined,overlay),dot=item('circle',{r:3,class:'curve-hover-dot'},undefined,overlay);
  const xBox=item('rect',{y:96,width:39,height:13,rx:3,class:'curve-axis-box'},undefined,overlay),xText=item('text',{y:105,'text-anchor':'middle',class:'curve-axis-value'},'',overlay),yBox=item('rect',{x:0,width:39,height:13,rx:3,class:'curve-axis-box'},undefined,overlay),yText=item('text',{x:19.5,'text-anchor':'middle',class:'curve-axis-value'},'',overlay);
  const label=item('text',{x:206,y:9,'text-anchor':'end',class:'curve-hover-label'},'',overlay);
  const xPoint=item('circle',{r:2.6,cy:92,class:'curve-hover-dot'},undefined,overlay);
  const yPoint=item('circle',{r:2.6,cx:31,class:'curve-hover-dot'},undefined,overlay);
  svg.insertBefore(overlay,pinLayer);

  function show(axis, value) {
   const rounded = Math.round(value * 10) / 10;
   const outdoor = axis === 'outdoor' ? rounded : outdoorForSupply(temperature,rounded);
   const supply = axis === 'supply' ? rounded : temperature(outdoor);
   if(outdoor!=null)selectedOutside=outdoor;
   const px = outdoor==null ? 31 : x(outdoor);
   const py = y(supply);
   const boxX = Math.max(31,Math.min(167,px-19.5));
   const boxY = Math.max(14,Math.min(79,py-6.5));
   const hasProjection = outdoor==null ? 'hidden' : 'visible';
   for(const element of [vertical,horizontal,dot,xPoint,xBox,xText]){
    element.setAttribute('visibility',hasProjection);
   }
   for(const [key,v] of Object.entries({x1:px,x2:px,y1:py,y2:92}))vertical.setAttribute(key,v);
   for(const [key,v] of Object.entries({x1:31,x2:px,y1:py,y2:py}))horizontal.setAttribute(key,v);
   dot.setAttribute('cx',px);
   dot.setAttribute('cy',py);
   xPoint.setAttribute('cx',px);
   yPoint.setAttribute('cy',py);
   xBox.setAttribute('x',boxX);
   xText.setAttribute('x',boxX+19.5);
   yBox.setAttribute('y',boxY);
   yText.setAttribute('y',boxY+9);
   xText.textContent=outdoor==null?'':outdoor.toFixed(1)+'°C';
   yText.textContent=supply.toFixed(1)+'°C';
   const readout=offset===model.reference_offset&&model.readout_outdoors?.[slope]?.includes(outdoor);
   label.textContent=outdoor==null?'Target out of range':axis==='supply'?'Estimated '+outdoor.toFixed(1)+'°C outside':(readout?'Controller ':'Estimated ')+supply.toFixed(1)+'°C';
   overlay.setAttribute('display','inline');
   svg.setAttribute('aria-label',n.name+(outdoor==null?': supply target out of range.':': outdoor '+outdoor.toFixed(1)+' degrees Celsius, estimated supply '+supply.toFixed(1)+' degrees Celsius.'));
  }

  function selection(event, includePlot=false, axis=null) {
   const matrix=svg.getScreenCTM();
   if(!matrix)return null;
   const point=svg.createSVGPoint();
   point.x=event.clientX;
   point.y=event.clientY;
   const local=point.matrixTransform(matrix.inverse());
   if(axis==='outdoor')return [axis,Math.max(-40,Math.min(30,30-(local.x-31)/175*70))];
   if(axis==='supply')return [axis,Math.max(low,Math.min(high,low+(92-local.y)/78*(high-low)))];
   const withinX=local.x>=31&&local.x<=206;
   const withinY=local.y>=14&&local.y<=92;
   if(withinX&&((local.y>=92&&local.y<=120)||(includePlot&&withinY))){
    return ['outdoor',30-(local.x-31)/175*70];
   }
   if(withinY&&local.x>=0&&local.x<=31)return ['supply',low+(92-local.y)/78*(high-low)];
   return null;
  }

  let touch=null,suppressTouchClick=false;
  svg.onclick=event=>{
   event.stopPropagation();
   if(suppressTouchClick||event.pointerType==='touch'){suppressTouchClick=false;hideProjection();return;}
   const value=selection(event);
   if(value){
    show(...value);
    pinAxis(...value);
   }
  };
  svg.onpointerdown=event=>{
   if(event.pointerType!=='touch'){
    suppressTouchClick=false;
    return;
   }
   if(touch||event.target?.closest?.('.curve-pin-remove'))return;
   const value=selection(event,true);
   if(!value)return;
   touch={id:event.pointerId,axis:value[0]};
   curveTouchActive=true;
   svg.setPointerCapture(event.pointerId);
   show(...value);
  };
  svg.onpointermove=event=>{
   if(event.pointerType==='touch'){
    if(touch?.id===event.pointerId){
     const value=selection(event,true,touch.axis);
     if(value)show(...value);
    }
    return;
   }
   const value=selection(event,true);
   if(value)show(...value);
   else hideProjection();
  };
  const hideProjection=()=>overlay.setAttribute('display','none');
  function finishTouch(event,pin){
   if(!touch||touch.id!==event.pointerId)return;
   const value=pin&&selection(event,true,touch.axis);
   touch=null;
   curveTouchActive=false;
   suppressTouchClick=pin;
   if(value)pinAxis(...value,false);
   hideProjection();
   if(redrawAfterCurveTouch){
    redrawAfterCurveTouch=false;
    requestAnimationFrame(()=>render());
   }
  }
  svg.onpointerup=event=>finishTouch(event,true);
  svg.onpointercancel=svg.onlostpointercapture=event=>finishTouch(event,false);
  svg.onpointerleave=svg.onblur=()=>{if(!touch)hideProjection();};
  const showOutdoor=value=>show('outdoor',Math.max(-40,Math.min(30,value)));
  svg.onfocus=()=>{if(!touch)showOutdoor(selectedOutside);};
  svg.onkeydown=event=>{
   if(!['ArrowLeft','ArrowRight','Home','End','Escape'].includes(event.key))return;
   event.preventDefault();
   if(event.key==='Escape')hideProjection();
   else showOutdoor(event.key==='Home'?30:event.key==='End'?-40:selectedOutside+(event.key==='ArrowLeft'?1:-1));
  };
 }
 const explore = svg.onkeydown;
 svg.onkeydown=e=>{
  if(e.key==='Delete'){
   delete pins.outdoor;
   delete pins.supply;
   renderPins();
   e.preventDefault();
  }else if(canEstimate && e.key==='Enter'){
   pinAxis(e.shiftKey?'supply':'outdoor',e.shiftKey?temperature(selectedOutside):selectedOutside);
   e.preventDefault();
  }else explore?.(e);
  e.stopPropagation();
 };
 if(!svg.onclick)svg.onclick=e=>e.stopPropagation();
 return svg;
}
