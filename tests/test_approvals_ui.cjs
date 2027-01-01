const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const source=fs.readFileSync(require('node:path').join(__dirname,'../network_dashboard/static/approvals.js'),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(reset=false){
 class Element{constructor(tag){this.tag=tag;this.children=[];this.textContent='';}append(...values){this.children.push(...values)}replaceChildren(...values){this.children=values}querySelectorAll(){return this.children.filter(e=>e.tag==='button')}}
 const items=new Element('div'),error=new Element('p'),posts=[];
 const item={id:'proposal-fixture',actor:'agent:Hermes',device:'pump-circuit-2',device_name:'Floors',action:'myuplink.change',reason:'<script>untrusted</script>',status:'awaiting_approval',approval:{expires_at:Date.now()/1000+900,payload:{field:'offset',expected:1,value:2},reasons:[{code:'daily_limit_reached',message:'Automatic daily allowance reached.'}]}};
 if(reset){item.action='myuplink.alarm_reset';item.device='heat-pump';item.device_name='Heat pump';item.approval.payload={field:'alarm',value:'11111111-1111-4111-8111-111111111111',expected:123};}
 const context={document:{querySelector:s=>s==='#approval-items'?items:error,createElement:tag=>new Element(tag)},location:{search:'?id=proposal-fixture',assign(){}},URLSearchParams,AbortSignal,
  fetch:async(path,options)=>{let body;if(options.method==='POST'){body=JSON.parse(options.body);posts.push({path,body,headers:options.headers});item.status='verified'}return {status:200,ok:true,json:async()=>path==='/api/auth/session'?{request_token:'fixture-csrf'}:item}}};
 vm.createContext(context);vm.runInContext(fs.readFileSync(require('node:path').join(__dirname,'../network_dashboard/static/command-ui.js'),'utf8'),context);vm.runInContext(source,context);return {items,error,posts};
}
test('review page reads only until an explicit owner decision, then submits the exact choice with CSRF',async()=>{
 const {items,posts}=fixture();await flush();assert.equal(posts.length,0);
 const card=items.children[0];assert.match(card.children.map(e=>e.textContent).join(' '),/Floors/);
 assert.equal(card.children.find(e=>e.textContent.startsWith('Reason:')).textContent,'Reason: <script>untrusted</script>');
 const explanation=card.children.find(e=>e.className==='approval-reasons');assert.ok(explanation);
 assert.ok(explanation.children.some(e=>e.textContent==='Automatic daily allowance reached.'));
 const approve=card.children.find(e=>e.tag==='button'&&e.textContent==='Approve this change');assert.ok(approve);
 await approve.onclick();assert.equal(posts.length,1);assert.deepEqual(posts[0].body,{approve:true});
 assert.equal(posts[0].headers['X-Dashboard-Token'],'fixture-csrf');
 assert.ok(!items.children[0].children.some(e=>e.textContent==='Approve this change'));
});

test('experimental reset requires explicit acknowledgment and sends it with the exact approval',async()=>{
 const {items,posts}=fixture(true);await flush();assert.equal(posts.length,0);
 const card=items.children[0],approve=card.children.find(e=>e.tag==='button'&&e.textContent.includes('Approve'));
 assert.ok(approve);assert.equal(approve.disabled,true);
 const label=card.children.find(e=>e.className==='reset-ack');assert.ok(label);
 const checkbox=label.children.find(e=>e.tag==='input');assert.ok(checkbox);
 checkbox.checked=true;checkbox.onchange();assert.equal(approve.disabled,false);
 await approve.onclick();assert.deepEqual(posts[0].body,{approve:true,reset_confirmed:true});
});
