const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../network_dashboard/static/command-ui.js'),'utf8');
function fixture(dom=false){
 class Element{constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.attributes={}}append(...v){this.children.push(...v)}replaceChildren(){this.children=[]}setAttribute(k,v){this.attributes[k]=v}}
 const body=new Element('body'),timers=[];
 const context={setTimeout:(fn,ms)=>{if(ms===800)fn();else timers.push({fn,ms});return timers.length},clearTimeout(){},Date,Error};
 if(dom)context.document={body,createElement:t=>new Element(t)};
 vm.createContext(context);vm.runInContext(source,context);
 return{api:context.HomeCommands,body,timers,createElement:t=>new Element(t)};
}
test('accepted without confirmation is attention, never success',()=>{
 const {api}=fixture();const v=api.describe({status:'uncertain',result:{delivery:'accepted',confirmation:'pending'}});
 assert.equal(v.tone,'attention');assert.match(v.title,/Awaiting confirmation/);
 assert.equal(api.describe({status:'failed',result:{delivery:'not_sent'}}).title,'Change not sent');
 assert.equal(api.describe({status:'uncertain',result:{}}).title,'Outcome unknown');
});
test('checking, sending and confirming have distinct progress labels',()=>{
 const {api}=fixture();const values=['checking','sending','confirming'].map(phase=>api.describe({status:'running',progress:{phase}}).title);
 assert.equal(new Set(values).size,3);
});
test('polling checks the same command and never submits a write',async()=>{
 const {api}=fixture(),urls=[];let n=0;
 const c=await api.wait('original-id',async url=>{urls.push(url);return ++n===1?{status:'running'}:{status:'verified'}});
 assert.equal(c.status,'verified');assert.equal(urls.length,2);assert.ok(urls.every(u=>u==='/api/commands/original-id'));
});
test('lost response offers a read-only resume, never a resend',async()=>{
 const {api,body}=fixture(true);let n=0;
 await assert.rejects(api.wait('saved-id',async()=>{n++;throw Error('network down')}),e=>e.commandHandled===true);
 assert.equal(n,1);const panel=body.children[0],buttons=panel.children[1].children;
 assert.ok(buttons.find(b=>b.textContent==='Check result'));
 assert.equal(panel.dataset.tone,'attention');
});
test('terminal uncertainty stays visible and offers refresh without a misleading recheck',async()=>{
 const {api,body,timers}=fixture(true);
 await assert.rejects(api.wait('saved-id',async()=>({status:'uncertain',result:{delivery:'accepted'}}),{refresh:async()=>{}}));
 const buttons=body.children[0].children[1].children;
 assert.ok(buttons.some(b=>b.textContent==='Refresh readings'));
 assert.ok(!buttons.some(b=>b.textContent==='Check result'));
 assert.equal(timers.length,0);
});
test('untrusted vendor/device prose is rendered as text, with no HTML insertion',()=>{
 const {api,body}=fixture(true);api.present({status:'failed',result:{message:'<script>bad()</script>'}});
 const panel=body.children[0];assert.equal(panel.children[0].children[2].textContent,'<script>bad()</script>');
 assert.equal(panel.children[0].attributes['aria-live'],'polite');
});

test('approval feedback stays in its inline host instead of floating over the page',()=>{
 const {api,body,createElement}=fixture(true),host=createElement('div');
 api.present({id:'approved-id',status:'verified'},{host,name:'Floors'});
 assert.equal(body.children.length,0);assert.equal(host.children.length,1);
 assert.equal(host.children[0].dataset.tone,'success');
});
