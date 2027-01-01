const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const read=name=>fs.readFileSync(path.join(__dirname,'../network_dashboard/static',name),'utf8');
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function fixture(search='?next=%2Fapprovals%3Fid%3Drequested-change',session=false){
 const nodes=Object.fromEntries(['#sign-in','#password','#sign-in button[type=submit]','#status','#login-intro'].map(k=>[k,{value:'fixture-only',disabled:false,textContent:''}]));
 const redirects=[],requests=[];
 const context={URL,URLSearchParams,AbortSignal,location:{origin:'https://home.test',pathname:'/login',search,replace:value=>redirects.push(value),assign:value=>redirects.push(value)},
  document:{querySelector:key=>nodes[key]},initializeCredentialPeek(){},resetCredentialFields(){nodes['#password'].value=''},
  fetch:async(url,options)=>{requests.push({url,options});return {ok:url==='/api/auth/session'?session:true,json:async()=>({})}}};
 vm.createContext(context);vm.runInContext(read('auth-navigation.js'),context);
 return {context,nodes,redirects,requests,start:()=>vm.runInContext(read('login.js'),context)};
}
test('login returns to the exact approval after password verification and does not approve it',async()=>{
 const f=fixture();f.start();await flush();assert.equal(f.redirects.length,0);
 await f.nodes['#sign-in'].onsubmit({preventDefault(){}});
 assert.deepEqual(f.redirects,['/approvals?id=requested-change']);assert.equal(f.nodes['#password'].value,'');
 assert.deepEqual(f.requests.map(r=>r.url),['/api/auth/session','/api/auth/login']);
 assert.match(f.nodes['#login-intro'].textContent,/review/);
});
test('an existing same-browser session continues without another password submission',async()=>{
 const f=fixture(undefined,true);f.start();await flush();
 assert.deepEqual(f.redirects,['/approvals?id=requested-change']);assert.equal(f.requests.length,1);
});
test('return destinations reject external URLs, slash/backslash tricks and unknown pages',()=>{
 const {context}=fixture(),safe=context.HomeAuth.safeDestination;
 for(const value of ['https://evil.test/','//evil.test/','/\\evil.test/','/\nevil.test/','/login?next=/login','/api/auth/logout','/unknown','javascript:alert(1)','/'+ 'a'.repeat(2048)])assert.equal(safe(value),'/');
 assert.equal(safe('/approvals?id=a%26b'),'/approvals?id=a%26b');assert.equal(safe('/#agents'),'/#agents');
});
test('expired-session navigation preserves the page and approval query',()=>{
 const f=fixture();Object.assign(f.context.location,{pathname:'/approvals',search:'?id=requested-change',hash:''});
 f.context.HomeAuth.signIn();assert.deepEqual(f.redirects,['/login?next=%2Fapprovals%3Fid%3Drequested-change']);
});
