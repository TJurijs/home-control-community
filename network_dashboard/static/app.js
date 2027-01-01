'use strict';
const $ = selector => document.querySelector(selector);
const el = (tag, cls, text) => {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
};
const value = (number, unit) => Number.isFinite(number) ? number + unit : '—';
const degrees = n => value(n, '°C');
const row = (...items) => {const div = el('div', 'row'); div.append(...items); return div;};
const link = (text, href) => Object.assign(el('a', 'button', text), {href});
const button = (text, onclick, cls) => Object.assign(el('button', cls, text), {type:'button', onclick});
const historyButton = n => button('History', () => openHistory(n), 'history-link');
const checked = node => {
  if (!node.checked_at) return 'No reading yet';
  const date = new Date(node.checked_at);
  return (node.freshness?.fresh === false ? 'Stale · ' : 'Checked ') + date.toLocaleString();
};
let data, settings, busy = false, generation = 0;
const message = text => {
  $('#status').textContent = text;
  $('#status').hidden = !text;
};

async function requestJSON(url, payload) {
  const headers = {'X-Dashboard-Request':'1'};
  const options = {headers, cache:'no-store', signal:AbortSignal.timeout(60000)};
  if (payload !== undefined) {
    headers['Content-Type'] = 'application/json';
    headers['X-Dashboard-Token'] = data?.request_token;
    Object.assign(options, {method:'POST', body:JSON.stringify(payload)});
  }
  const response = await fetch(url, options);
  if (response.status === 401) location.replace('/login');
  const body = await response.json();
  if (!response.ok) throw Error(body.error || body.message || 'Request failed.');
  return body;
}

async function submit(path, payload = {}) {
  if (busy) return;
  busy = true;
  message('Checking with the dashboard…');
  try {
    let result = await requestJSON('/api/' + path, payload);
    if (path === 'auth/logout') return location.replace('/login');
    const id = result.command_id;
    for (let i=0; id && i<90 && ['queued','running'].includes(result.status); i++) {
      await new Promise(resolve => setTimeout(resolve, 1000));
      result = await requestJSON('/api/commands/' + encodeURIComponent(id));
    }
    const ok = !id || ['verified','completed'].includes(result.status);
    if (ok) pumpDrafts.clear();
    await load();
    message(ok ? result.message || 'Updated.' :
      (result.result?.message || result.message || 'Could not confirm the result.') + ' Refresh readings before trying again.');
  } catch (error) {
    message(error.message + ' Check the current readings before repeating a change.');
  } finally {busy = false;}
}

function circuit(n) {
  const card = el('article'), stats = el('div','circuit-data'), graph = el('div'), fields = el('div','preview');
  card.append(row(el('h3',null,n.name), historyButton(n)), stats, graph, fields);
  for (const [label, point] of [['Supply', n.supply],['Target',n.target],['Return',n.return]]) {
    const stat = el('div');
    stat.append(el('small',null,label),el('strong',null,degrees(point?.value)));
    stats.append(stat);
  }
  const draw = () => graph.replaceChildren(curveGraph(n, true));
  draw();
  for (const field of ['slope','offset']) {
    const spec = n.settings[field];
    if (!Number.isFinite(spec.value)) continue;
    const label = el('label',null,field==='slope' ? 'Slope' : 'Offset');
    const input = Object.assign(el('input'), {type:'number', step:1,
      min:spec.minValue ?? (field==='slope'?1:-10), max:spec.maxValue ?? (field==='slope'?15:10),
      value:pumpDrafts.get(n.id+field) ?? spec.value, required:true});
    const apply = button('Apply '+field, () => {
      if (input.reportValidity() && confirm(n.name + ' · change ' + field + ' from ' + spec.value + ' to ' + input.value + '?'))
        submit('myuplink/change', {circuit:n.circuit,field,value:input.valueAsNumber,expected:spec.value});
    },'primary');
    apply.disabled = input.valueAsNumber === spec.value;
    input.oninput = () => {
      apply.disabled = !input.validity.valid || input.valueAsNumber === spec.value;
      if (!input.validity.valid) return;
      pumpDrafts.set(n.id+field, input.valueAsNumber);
      draw();
    };
    label.append(input);
    fields.append(label);
    if (spec.writable && data.deployment.controls_enabled) fields.append(apply);
  }
  fields.append(button('Reset preview', () => {
    for (const field of ['slope','offset']) pumpDrafts.delete(n.id+field);
    card.replaceWith(circuit(n));
  }));
  if (!data.demo) card.append(el('small',null,checked(n)));
  return card;
}

function overview(root) {
  const nodes = data.graph.nodes;
  const byId = id => nodes.find(n => n.id===id);
  if (!nodes.length) {
    const card = el('article');
    card.append(el('h3',null,'Connect your first device'),el('p',null,'Add a heating system, room sensors or solar production. Each connection is optional.'), el('p'));
    card.append(link('Set up connections','#connections')); root.append(card);
    return;
  }
  const alarms = data.myuplink.pump_alarms;
  if (byId('heat-pump') && alarms?.status !== 'ok') root.append(el('p','warning','Pump alarm status unavailable.'));
  for (const item of alarms?.items || []) root.append(el('p','warning',item.header || 'Active pump alarm'));
  const solar = byId('solar-plant'), outdoor = byId('pump-outdoor'), power = byId('pump-electrical');
  const strip = el('section','strip');
  for (const [node, title, text] of [
    [outdoor,'Outdoor',degrees(outdoor?.temperature)],
    [power,'Heat pump input',value(power?.total_power?.value,' kW')],
    [solar,'Solar power',value(solar?.solar_power_kw,' kW')],
    [solar,'Generated today',value(solar?.solar_today_kwh,' kWh')]]) {
    if (!node) continue;
    const stat = el('div','stat');
    const read = button(text, () => openHistory(node), 'reading' + (node.solar?' solar':''));
    read.title = 'Open history';
    stat.append(el('small',null,title),read);
    if (!data.demo) stat.append(el('small',null,checked(node)));
    strip.append(stat);
  }
  if (strip.childElementCount) root.append(strip);
  const circuits = nodes.filter(n => n.kind==='heatingcurve');
  if (circuits.length) {
    const grid = el('div','grid circuits');
    const head = row(el('h2',null,'Heating circuits'),el('small',null,'Estimated curves · Select an axis to pin a value'));
    root.append(head,grid);
    for (const node of circuits) grid.append(circuit(node));
  }
  const rooms = nodes.filter(n => n.smartlife);
  if (!rooms.length) return;
  const grid = el('div','grid');
  root.append(el('h2',null,'Rooms & sensors'),grid);
  for (const room of rooms) {
    const card = el('article','room');
    card.append(row(el('h3',null,room.name),historyButton(room)),
      el('strong','reading',Number.isFinite(room.temperature) ? degrees(room.temperature) : (room.kind || 'Device')));
    const details = [];
    if (room.target != null) details.push('Target ' + degrees(room.target));
    if (room.battery != null) details.push('Battery ' + value(room.battery,'%'));
    if (room.online !== true) details.push(room.online===false?'Offline':'Connection unknown');
    card.append(el('p',null,details.join(' · ')));
    if (!data.demo) card.append(el('small',null,checked(room)));
    const rule = room.controls?.temp_set;
    if (data.deployment.controls_enabled && rule?.type==='number' && Number.isFinite(room.target)) {
      const form = el('form'), label = el('label',null,'Target °C');
      const input = Object.assign(el('input'), {type:'number',min:rule.min,max:rule.max,step:rule.step||1,required:true,value:room.target});
      label.append(input);
      form.append(label,el('button','primary','Apply'));
      form.onsubmit = e => {
        e.preventDefault();
        if (input.valueAsNumber !== room.target)
          submit('smartlife/'+room.id+'/control',{code:'temp_set',value:input.valueAsNumber,expected:room.target});
      };
      card.append(form);
    }
    grid.append(card);
  }
}

function connections(root) {
  if (data.demo) {
    root.append(el('p',null,'This temporary home runs on generated data. Use the setup guide to connect your own equipment in live mode.'));
    return;
  }
  function section(name, state, path, help) {
    const card = el('article');
    const heading = row(el('h3',null,name));
    if (state.saved || state.linked) heading.append(button('Refresh readings',()=>submit(path)));
    card.append(heading,el('p',null,help),el('small',null,state.error || state.message || checked(state)));
    root.append(card);
    return card;
  }
  function credentials(card,path,fields) {
    const form = el('form');
    for (const [name,text,type] of fields) {
      const label = el('label',null,text);
      label.append(Object.assign(el('input'),{name,type,required:true,autocomplete:'off'}));
      form.append(label);
    }
    form.append(el('button','primary','Connect'));
    form.onsubmit = e => {
      e.preventDefault();
      const values = Object.fromEntries(new FormData(form));
      form.reset();
      submit(path,values);
    };
    card.append(form);
  }
  const pump = section('myUplink',data.myuplink,'myuplink/read','SHK200S · Check that the parameter mapping matches your installation.');
  credentials(pump,'myuplink/credentials',[['client_id','Client identifier','text'],['client_secret','Client secret','password']]);
  section('Smart Life',data.smartlife,'smartlife/refresh','Use tuya-begin and tuya-check on the host to link a sharing account.');
  const solar = section('SOLARMAN Smart',data.solarman,'solarman/read',data.solarman.application_ready?'Sign in to your plant account.':'Run the solar setup command on the host to register an approved app first.');
  if (data.solarman.application_ready) credentials(solar,'solarman/connect',[['email','Email','email'],['password','Password','password']]);
  const card = el('article'), form = el('form'), label = el('label',null,'Read interval in minutes');
  const input = Object.assign(el('input'),{type:'number',required:true,min:1,max:1440,value:data.collection.interval_seconds/60});
  label.append(input);
  form.append(label,el('button',null,'Save interval'));
  form.onsubmit = e => {e.preventDefault();submit('settings/monitoring',{interval_minutes:input.valueAsNumber});};
  card.append(el('h3',null,'Monitoring'),form);
  root.append(card);
}

function agents(root) {
  const panel = el('article'), tools = el('div','tools');
  panel.append(el('h3',null,'Agent access'),el('p',null,data.demo?'Demo tokens are temporary. Only sample readings are available.':'Choose the devices and fields each client can read. Grant controls separately.'),tools);
  tools.append(link('Create token','/agent-permissions'),link('Review changes','/approvals'),link('API documentation','/api-docs'));
  root.append(panel);
  for (const agent of settings.agents) {
    const card = el('article'), actions = el('div','tools');
    card.append(el('h3',null,agent.id),el('p',null,agent.enabled ? agent.control_count+' controls' : 'Revoked'),actions);
    if (agent.managed && agent.enabled) {
      actions.append(link('Permissions','/agent-permissions?agent='+encodeURIComponent(agent.id)),
        button('Revoke',()=>{if(confirm('Revoke access for '+agent.id+'?')) submit('settings/agents/'+encodeURIComponent(agent.id)+'/revoke');}));
    }
    root.append(card);
  }
}

function render() {
  const page = location.hash.slice(1);
  const route = page==='connections'?connections:page==='agents'?agents:overview;
  if (!data || (route===agents && !settings)) return;
  if (curveTouchActive) {redrawAfterCurveTouch = true; return;}
  for (const a of document.querySelectorAll('nav a')) {
    if (a.hash==='#'+route.name) {
      a.setAttribute('aria-current','page');
      $('#page').textContent=a.textContent;
    } else a.removeAttribute('aria-current');
  }
  $('#mode').textContent = data.demo ? 'Demo · Sample data' : data.deployment.controls_enabled ? 'Controls enabled' : 'Read only';
  const content = document.createDocumentFragment();
  route(content);
  $('#content').replaceChildren(content);
}

async function load() {
  const id = ++generation;
  try {
    const current = await requestJSON('/api/state');
    const access = location.hash==='#agents' ? await requestJSON('/api/settings') : null;
    if (id!==generation) return;
    data = current;
    settings = access;
    render();
  } catch (error) {message(error.message);}
}
window.addEventListener('hashchange',()=>{message('');load();});
$('#logout').onclick = () => submit('auth/logout');
setInterval(() => {
  if (!document.hidden && !busy && !data?.demo && !$('#history-dialog').open &&
      !['#agents','#connections'].includes(location.hash) && !document.activeElement.closest('input,form,svg')) load();
},60000);
load();
