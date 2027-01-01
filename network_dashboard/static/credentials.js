"use strict";
// One masked field and one Peek/Hide control for saved credentials and new input.
// Plaintext is fetched only on explicit Peek or Save, never in dashboard state.
let credentialController=null;
function hideCredentialPeek(){credentialController?.hide()}
function resetCredentialFields(){credentialController?.reset()}
function setCredentialSaved(saved){credentialController?.setSaved(Boolean(saved))}
function refreshCredentialToggles(){credentialController?.refresh()}
function hasCredentialChanges(){return credentialController?.changed()||false}
async function credentialValues(){return credentialController?credentialController.values():{}}

function initializeCredentialPeek(options={}){
 const configured=options.fields||{};
 const records=[...(options.scope||document).querySelectorAll('[data-password-toggle]')].map(toggle=>{
  const id=toggle.dataset.passwordToggle,input=document.getElementById(id);
  if(!input)return null;
  const configuredKey=Object.keys(configured).find(key=>configured[key]===id);
  return{input,toggle,key:configuredKey||id,bound:Boolean(configuredKey),saved:false,dirty:false,
   revealed:false,revision:0,nonce:0,loading:false,timer:null,
   placeholder:input.placeholder||'',required:input.required,
   label:toggle.dataset.credentialLabel||id.replace(/-/g,' ')};
 }).filter(Boolean);
 let epoch=0,pending=null;
 const target=()=>typeof options.target==='function'?options.target():null;
 const error=message=>{if(typeof options.error==='function')options.error(message)};
 const changedField=record=>record.dirty||(!record.revealed&&Boolean(record.input.value));
 function refresh(){
  for(const record of records){
   const {input,toggle}=record,visible=input.type==='text';
   input.placeholder=record.saved&&!changedField(record)?'********':record.placeholder;
   input.required=Boolean(record.required&&(!record.saved||changedField(record)));
   toggle.textContent=record.loading?'Opening…':visible?'Hide':'Peek';
   toggle.disabled=record.loading;
   toggle.setAttribute('aria-label',(visible?'Hide ':'Peek ')+record.label);
   toggle.setAttribute('aria-pressed',String(visible));
   toggle.setAttribute('aria-controls',input.id||toggle.dataset.passwordToggle);
  }
 }
 function mask(record){
  record.nonce++;clearTimeout(record.timer);record.timer=null;record.loading=false;
  record.input.type='password';
  if(record.revealed&&!record.dirty)record.input.value='';
  record.revealed=false;
 }
 function hide(){
  epoch++;pending=null;
  for(const record of records)mask(record);
  refresh();
 }
 function expire(record){
  clearTimeout(record.timer);
  record.timer=setTimeout(()=>{mask(record);refresh()},30000);
 }
 function reset(){
  hide();
  for(const record of records){record.input.value='';record.saved=false;record.dirty=false;record.revision++}
  refresh();
 }
 function setSaved(saved){
  for(const record of records){
   const next=Boolean(record.bound&&saved);
   if(record.saved&&!next){mask(record);record.revision++}
   record.saved=next;
  }
  refresh();
 }
 function stored(){
  const selected=target(),started=epoch;
  if(!selected||typeof options.request!=='function')return Promise.reject(Error('Saved credentials are unavailable.'));
  if(pending&&pending.target===selected&&pending.epoch===started)return pending.promise;
  const item={target:selected,epoch:started};
  item.promise=Promise.resolve().then(()=>options.request('/api/secrets/'+encodeURIComponent(selected)+'/peek')).then(value=>{
   if(!value||typeof value!=='object')throw Error('Saved credentials could not be opened.');
   const result={};
   for(const key of Object.keys(configured)){
    if(typeof value[key]!=='string'||!value[key]||value[key].length>4096)throw Error('Saved credentials could not be opened.');
    result[key]=value[key];
   }
   return result;
  }).finally(()=>{if(pending===item)pending=null});
  pending=item;
  return item.promise;
 }
 async function peek(record){
  if(record.loading)return;
  if(record.input.type==='text'){mask(record);refresh();return}
  if(changedField(record)){
   record.dirty=true;record.input.type='text';expire(record);refresh();return;
  }
  if(!record.saved){record.input.type='text';expire(record);refresh();return}
  const started=epoch,selected=target(),revision=record.revision,nonce=++record.nonce;
  record.loading=true;refresh();
  try{
   const values=await stored();
   if(started!==epoch||selected!==target()||revision!==record.revision||nonce!==record.nonce||document.hidden||changedField(record))return;
   record.input.value=values[record.key];record.revealed=true;record.input.type='text';expire(record);
  }catch(exception){if(started===epoch&&selected===target()&&nonce===record.nonce)error(exception.message||'Saved credentials could not be opened.')}
  finally{if(nonce===record.nonce)record.loading=false;refresh()}
 }
 async function values(){
  const started=epoch,selected=target(),revisions=records.map(record=>record.revision),result={};
  const needed=[];
  for(const record of records){
   if(changedField(record)){
    if(!record.input.value)throw Error('Enter '+record.label+'.');
    result[record.key]=record.input.value;
   }else if(record.revealed&&record.input.value){result[record.key]=record.input.value}
   else if(record.saved){needed.push(record)}
   else throw Error('Enter '+record.label+'.');
  }
  if(needed.length){
   const saved=await stored();
   if(started!==epoch||selected!==target()||document.hidden||records.some((record,index)=>record.revision!==revisions[index]))throw Error('Credentials changed while opening. Try Save again.');
   for(const record of needed)result[record.key]=saved[record.key];
  }
  return result;
 }
 for(const record of records){
  record.input.type='password';
  record.toggle.type='button';
  record.toggle.onclick=()=>peek(record);
  record.input.addEventListener('input',()=>{
   record.dirty=true;record.revealed=false;record.revision++;record.nonce++;record.loading=false;
   if(record.input.type==='text')expire(record);
   refresh();
  });
 }
 const visibility=()=>{if(document.hidden)hide()};
 const controller={hide,reset,setSaved,refresh,changed:()=>records.some(changedField),values,
  dispose:()=>{hide();for(const r of records){r.input.value='';r.revision++}document.removeEventListener('visibilitychange',visibility);window.removeEventListener('pagehide',hide)}};
 if(options.global!==false){credentialController=controller;document.getElementById('credentials')?.addEventListener('toggle',()=>{if(!document.getElementById('credentials').open)hide()})}
 document.addEventListener('visibilitychange',visibility);
 window.addEventListener('pagehide',hide);
 refresh();
 return controller;
}
