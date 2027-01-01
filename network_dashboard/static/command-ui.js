(function(root){
 'use strict';
 const busy=new Set(['queued','running']);
 function describe(c){
  const r=c.result||{},phase=c.progress?.phase||r.phase;
  if(busy.has(c.status))return{tone:'working',title:({checking:'Checking current setting',sending:'Sending change',confirming:'Waiting for device confirmation'})[phase]||(c.status==='queued'?'Waiting to start':'Working...'),detail:c.action==='myuplink.change'?'Sending once, then checking what the pump reports.':'Your request will not be sent twice.'};
  if(c.status==='verified'||r.confirmation==='confirmed')return{tone:'success',title:'Change confirmed',detail:r.message||'The reported device setting matches your request.'};
  if(c.status==='completed')return{tone:'success',title:'Completed',detail:r.message||'The operation completed.'};
  if(c.status==='uncertain')return{tone:'attention',title:r.delivery==='accepted'?'Awaiting confirmation':'Outcome unknown',detail:r.message||'Refresh readings before making another change. This request will not be sent again automatically.'};
  if(c.status==='failed')return{tone:'error',title:r.delivery==='not_sent'?'Change not sent':'Could not complete',detail:r.message||'The operation could not complete. Check the current readings.'};
  return{tone:'attention',title:({awaiting_approval:'Waiting for your approval',rejected:'Request rejected',expired:'Approval expired'})[c.status]||'Check result',detail:r.message||''};
 }
 function label(c){const a=c.action||'';return a==='myuplink.alarm_reset'?'Pump alarm reset':a==='smartlife.control'?'Thermostat change':a==='myuplink.change'?'Heating setting':a.startsWith('internet.')?'Internet access':a.includes('refresh')?'Refresh readings':'Home operation'}
 let panel,dismiss,signature='';
 function present(c,options={}){
  if(!root.document)return;
  const host=options.host||document.querySelector?.('dialog[open]')||document.body;
  const next=JSON.stringify([c.id,c.status,c.progress?.phase,c.result,options.name]);if(next===signature&&panel?.parentNode===host)return;signature=next;
  clearTimeout(dismiss);
  if(!panel){panel=document.createElement('section');panel.className='command-feedback';panel.setAttribute('aria-label','Operation result')}
  host.append(panel);
  panel.hidden=false;panel.replaceChildren();const view=describe(c);panel.dataset.tone=view.tone;
  const copy=document.createElement('div');copy.className='command-feedback-copy';copy.setAttribute('role','status');copy.setAttribute('aria-live','polite');
  for(const [tag,text]of [['small',options.name||label(c)],['strong',view.title],['p',view.detail]]){const e=document.createElement(tag);e.textContent=text;copy.append(e)}panel.append(copy);
  const actions=document.createElement('div');actions.className='command-feedback-actions';
  function button(text,fn){const b=document.createElement('button');b.type='button';b.textContent=text;b.onclick=async()=>{b.disabled=true;try{await fn()}catch{}finally{b.disabled=false}};actions.append(b)}
  if(!busy.has(c.status)&&['uncertain','failed'].includes(c.status)&&options.refresh)button('Refresh readings',options.refresh);
  if(c.status==='uncertain'&&options.check)button('Check result',options.check);
  button('Dismiss',()=>{panel.hidden=true});panel.append(actions);
  if(view.tone==='success')dismiss=setTimeout(()=>{panel.hidden=true},7000);
 }
 async function wait(id,request,options={}){
  const until=Date.now()+(options.timeout||180000);let c={id,status:'queued',action:options.action};
  const check=()=>wait(id,request,options).catch(()=>{});
  try{
   while(Date.now()<until){
     c=await request('/api/commands/'+encodeURIComponent(id));
     if(!options.quietProgress||!busy.has(c.status)&&c.status!=='completed')present(c,options);
    if(!busy.has(c.status)){
     if(['failed','uncertain','rejected','expired'].includes(c.status)){const e=Error(describe(c).detail);e.commandHandled=true;e.command=c;throw e}
     return c;
    }
    await new Promise(resolve=>setTimeout(resolve,800));
   }
   throw Error('Operation still pending');
  }catch(e){
   if(!e.commandHandled){c={...c,status:'uncertain',result:{message:'The result could not be retrieved. Check result resumes checking this same request; no change will be resent.'}};present(c,{...options,check});e.commandHandled=true;e.command=c}
   throw e;
  }
 }
 root.HomeCommands={describe,present,wait,label,visible:()=>Boolean(panel&&!panel.hidden)};
 root.document?.addEventListener?.('close',()=>{if(panel)document.body.append(panel)},true);
})(typeof window==='undefined'?globalThis:window);
