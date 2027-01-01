const test=require('node:test'),assert=require('node:assert/strict');
const model=require('../network_dashboard/static/agent-permissions.js');
const schema={devices:[{id:'router',group:'routers',reads:['state','history','alerts'],readings:[{id:'status'},{id:'wireless_networks'}],controls:[]},
 {id:'room',group:'tuya',reads:['state','history','alerts'],readings:[{id:'temperature'},{id:'target'},{id:'battery'}],controls:[{id:'target_temperature',read_field:'target',defaults:{min:18,max:23,max_delta:1,cooldown_seconds:900,daily_limit:4}}]},
 {id:'power',group:'tuya',reads:['state','history','alerts'],readings:[{id:'power'}],controls:[{id:'switch',read_field:'power',defaults:{}}]},
 {id:'floor',group:'heating',reads:['state','history','alerts'],readings:[{id:'settings.offset'}],controls:[{id:'curve_offset',read_field:'settings.offset',defaults:{}}]},
 {id:'phone',group:'network',reads:['state','history','alerts'],readings:[{id:'status'},{id:'internet_access'}],controls:[{id:'internet_access',read_field:'internet_access',defaults:{min:0,max:1,max_delta:1,cooldown_seconds:60,daily_limit:12}}]}]};
test('read-all resolves current device IDs and never grants controls',()=>{
 const draft=model.empty();model.preset(draft,schema,'read-all');
 assert.deepEqual(Object.keys(draft.read_scopes),['router','room','power','floor','phone']);assert.deepEqual(draft.controls,[]);
 assert.deepEqual(draft.state_fields.room,['temperature','target','battery']);
 assert.equal(draft.read_scopes.future,undefined);
});
test('bulk Tuya adjustment only grants thermostat targets and preserves custom limits',()=>{
 const draft=model.empty();model.preset(draft,schema,'adjust-tuya');
 assert.deepEqual(draft.controls.map(c=>[c.device,c.capability]),[['room','target_temperature']]);
 assert.deepEqual(draft.read_scopes,{room:['state']});draft.controls[0].limits.max=22;
 assert.deepEqual(draft.state_fields,{room:['target']});
 model.preset(draft,schema,'adjust-tuya');assert.equal(draft.controls[0].limits.max,22);
 assert.equal(schema.devices[1].controls[0].defaults.max,23);
});
test('removing state read removes device controls and clear preserves identity',()=>{
 const draft=model.empty();draft.id='hermes';draft.requests_per_minute=60;
 model.preset(draft,schema,'adjust-tuya');model.read(draft,'room','state',false);assert.deepEqual(draft.controls,[]);
 model.preset(draft,schema,'read-tuya');assert.deepEqual(Object.keys(draft.read_scopes),['room','power']);
 model.preset(draft,schema,'clear');assert.deepEqual(draft.read_scopes,{});assert.equal(draft.id,'hermes');assert.equal(draft.requests_per_minute,60);
});
test('parameter-level reads remain independent and removing a required read removes control',()=>{
 const draft=model.empty(),room=schema.devices[1];model.parameter(draft,room,'temperature',true);
 assert.deepEqual(draft.state_fields.room,['temperature']);model.control(draft,room,room.controls[0],true);
 assert.deepEqual(draft.state_fields.room,['temperature','target']);model.parameter(draft,room,'target',false);
 assert.deepEqual(draft.controls,[]);assert.deepEqual(draft.state_fields.room,['temperature']);
});
test('internet and router presets stay separate from thermostat and configuration controls',()=>{
 const draft=model.empty();model.preset(draft,schema,'internet');assert.deepEqual(draft.controls.map(c=>c.device),['phone']);
 model.preset(draft,schema,'read-routers');assert.deepEqual(draft.state_fields.router,['status','wireless_networks']);
 assert.deepEqual(draft.controls.map(c=>c.device),['phone']);model.preset(draft,schema,'internet',false);assert.deepEqual(draft.controls,[]);
});
test('missing readings stay visible when selected but are omitted from fresh bulk grants',()=>{
 const draft=model.empty(),device={id:'room',reads:['state','history','alerts'],readings:[{id:'temperature',reported:true},{id:'battery',reported:false}],controls:[]};
 assert.deepEqual(model.readings(draft,device).map(r=>r.id),['temperature']);
 model.device(draft,device,true);assert.deepEqual(draft.state_fields.room,['temperature']);
 model.parameter(draft,device,'battery',true);assert.deepEqual(model.readings(draft,device).map(r=>r.id),['temperature','battery']);
 model.device(draft,device,true);assert.deepEqual(draft.state_fields.room,['temperature','battery']);
});
