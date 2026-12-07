// Control-room screen: reads the boat's state from the local API and drives the 3D view and the instruments.
// Every word and number on screen comes from the API (docs/API_PANEL.md); nothing is made up here.
import { createScene } from '/panel/scene.js';

const $ = id => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const pad = n => String(n).padStart(2, '0');
const hhmm = ts => { const d = new Date(ts * 1000); return pad(d.getHours()) + ':' + pad(d.getMinutes()); };
const hhmmss = ts => { const d = new Date(ts * 1000); return hhmm(ts) + ':' + pad(d.getSeconds()); };
const ago = s => { s = Math.max(0, Math.round(s)); if (s < 60) return s + ' s'; const m = Math.floor(s / 60); if (m < 60) return m + ' min ' + pad(s % 60) + ' s'; return Math.floor(m / 60) + ' h ' + pad(m % 60) + ' min'; };
const UNIT = { degC: '°C' };
const fmt = v => v == null || !isFinite(v) ? '–' : Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2);
// The readings an owner and the engineer on watch look at first, in this order.
const KEY_READINGS = ['er-coolant-temp', 'me-raw-water-flow', 'me-exhaust-temp', 'me-oil-pressure', 'er-air-temp', 'er-smoke', 'er-bilge'];
const LEVEL_STATE = { ALARM: 'alarm', WARNING: 'warning', CAUTION: 'caution' };
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

const st = {
  vessel: null, span: {}, spaces: [], incidents: [], faults: [], demo: null, sensors: [], cameras: [],
  token: sessionStorage.getItem('yw.tok'), op: sessionStorage.getItem('yw.op'),
  shown: 0, lastOk: 0, online: false, seenSpaces: new Set(), sound: false, pending: null,
  gov: null, busy: new Set(),
};
const ROLE_NAME = { captain: 'Captain', chief_engineer: 'Chief engineer', engineer: 'Engineer' };

// ---------- API ----------
async function api(path, { method = 'GET', body, auth = false } = {}) {
  const headers = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (auth && st.token) headers.Authorization = 'Bearer ' + st.token;
  const r = await fetch(path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, cache: 'no-store' });
  let data = null; try { data = await r.json(); } catch { /* frames and empty bodies */ }
  if (r.status === 401 && auth) { signOut(); }
  if (!r.ok) { const e = new Error((data && data.detail) || ('HTTP ' + r.status)); e.status = r.status; throw e; }
  return data;
}

// ---------- 3D ----------
let scene = null;
const labelEls = {};
try {
  scene = createScene($('gl'), {
    reducedMotion: reducedMotion.matches,
    onSpaceClick: id => focusSpace(id, true),
    onViewChange: v => markView(v),
    onEmptyClick: () => { if (scene.view !== 'overview') focusSpace('overview', true); },   // click the sea: whole boat
    onHover: id => hoverSpace(id),
    onLabels: list => list.forEach(({ id, x, y, visible }) => {
      const e = labelEls[id]; if (!e) return;
      const lab = e.dataset.s; const show = visible && (scene.view === id || (scene.view === 'overview' && (lab !== 'normal' || e.dataset.hover === '1')));
      e.classList.toggle('on', show); e.style.left = x + 'px'; e.style.top = y + 'px';
    }),
  });
  reducedMotion.addEventListener('change', e => scene.setReducedMotion(e.matches));
} catch (err) {
  $('gl').hidden = true; $('nogl').hidden = false;
}
let manualView = false;
function focusSpace(id, manual) {
  if (!scene) return; manualView = !!manual;
  if (id === 'overview' || scene.view === id && manual) scene.overview(); else scene.focus(id);
}
function markView(v) { document.querySelectorAll('.space').forEach(b => b.setAttribute('aria-current', String(b.dataset.space === v))); }
// Hovering a compartment on the boat shows its tag; the tag stays a moment so the pointer can reach it and click.
let hoverOff = null;
function hoverSpace(id) {
  clearTimeout(hoverOff);
  if (id) { for (const [k, e] of Object.entries(labelEls)) e.dataset.hover = k === id ? '1' : '0'; scene && scene.setHover(id); return; }
  hoverOff = setTimeout(() => { Object.values(labelEls).forEach(e => { e.dataset.hover = '0'; }); scene && scene.setHover(null); }, 700);
}
document.addEventListener('keydown', e => { if (e.key === 'Escape' && scene && scene.view !== 'overview' && !document.querySelector('dialog[open]')) focusSpace('overview', true); });

// ---------- build once from /api/vessel ----------
async function boot() {
  try { st.vessel = await api('/api/vessel'); } catch { setTimeout(boot, 2000); return; }
  const v = st.vessel;
  st.spaces = v.spaces;
  const nav = $('spaces');
  for (const s of v.spaces) {
    // a button per compartment: click to fly there, click again (or the sea, or Esc) for the whole boat
    const b = el('button', 'space'); b.type = 'button'; b.dataset.space = s.id;
    const dot = el('span', 'dot'); const txt = el('span'); txt.append(el('span', 'nm', s.name), el('span', 'st', 'Normal'));
    b.append(dot, txt); b.addEventListener('click', () => focusSpace(s.id, true));
    b.addEventListener('mouseenter', () => hoverSpace(s.id)); b.addEventListener('mouseleave', () => hoverSpace(null));
    nav.append(b);
    // the compartment's tag on the boat: click it to fly there, click it again (or the sea, or Esc) for the whole boat
    const lab = el('button', 'zl'); lab.type = 'button'; lab.dataset.s = 'normal'; lab.append(el('b', null, s.name), el('span', null, 'Normal'));
    lab.addEventListener('click', () => focusSpace(s.id, true));
    lab.addEventListener('mouseenter', () => hoverSpace(s.id)); lab.addEventListener('mouseleave', () => hoverSpace(null));
    $('labels').append(lab); labelEls[s.id] = lab;
  }
  // readings: the chosen few, in order
  const ul = $('readings');
  for (const id of KEY_READINGS) {
    const s = v.sensors.find(x => x.id === id); if (!s) continue;
    const li = el('li', 'rd'); li.dataset.id = id; li.dataset.s = 'ok';
    const top = el('div', 'top'); const nm = el('span', 'name', s.short_name || s.name); nm.append(el('span', 'flag'));
    const val = el('span', 'val', '–'); top.append(nm, val);
    const g = el('div', 'gauge'); g.append(el('i'), el('b')); g.hidden = true;
    li.append(top, g); ul.append(li);
  }
  const withSensors = new Set(v.sensors.map(s => s.space));
  const bare = v.spaces.filter(s => !withSensors.has(s.id)).map(s => s.name);
  $('otherSpaces').textContent = bare.length ? bare.join(' and ') + ': no sensors fitted, watched by camera.' : '';
  // operators for sign-in
  const ops = $('ops');
  for (const o of v.operators || []) {
    const b = el('button', 'op'); b.type = 'button'; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', 'false'); b.dataset.op = o.id;
    b.append(document.createTextNode(o.name));
    b.addEventListener('click', () => { ops.querySelectorAll('.op').forEach(x => x.setAttribute('aria-checked', String(x === b))); $('pin').focus(); });
    ops.append(b);
  }
  paintUser();
  tick(); setInterval(tick, 1000);
  camTick(); setInterval(camTick, 3000);
  frameTick();
}

// ---------- polling ----------
async function tick() {
  $('clock').textContent = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
  $('date').textContent = new Date().toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
  try {
    const [inc, tel] = await Promise.all([api('/api/incidents'), api('/api/telemetry')]);
    // what the governor has done or is waiting for: only needed while something is wrong
    if ((inc.incidents || []).length) { try { st.gov = await api('/api/governor/actions?limit=60'); } catch { /* keep the last */ } }
    st.incidents = inc.incidents || []; st.faults = inc.faults || []; st.demo = inc.demo || null; st.sensors = tel.sensors || []; st.engine = (tel.sim && tel.sim.engines && tel.sim.engines[0]) || null;
    st.lastOk = Date.now(); st.online = true;
  } catch { if (Date.now() - st.lastOk > 4000) st.online = false; }
  render();
}
async function camTick() { try { st.cameras = (await api('/api/cameras')).cameras || []; paintCams(); } catch { /* shown by the status bar */ } }
// Camera pictures are drawn on canvases: a new frame is fetched and fully decoded off screen, then painted over the
// old one in one step, so a tile never goes blank between frames (swapping an <img> src re-fetched and flashed).
function paintFrame(cv, bmp) {
  if (cv.width !== bmp.width) cv.width = bmp.width;
  if (cv.height !== bmp.height) cv.height = bmp.height;
  cv.getContext('2d').drawImage(bmp, 0, 0);
}
function frameTick() {
  const lead = leadCamera();
  document.querySelectorAll('.cam canvas[data-cam]').forEach(cv => {
    const id = cv.dataset.cam, due = id === lead ? 100 : 125, now = performance.now();   // about 8 to 10 frames a second
    if (cv.dataset.busy === '1' || now - (+cv.dataset.t || 0) < due) return;
    cv.dataset.busy = '1'; cv.dataset.t = now;
    fetch('/api/cameras/' + encodeURIComponent(id) + '/frame.jpg', { cache: 'no-store' })
      .then(r => (r.ok ? r.blob() : Promise.reject(r.status)))
      .then(b => createImageBitmap(b))
      .then(bmp => {
        paintFrame(cv, bmp);
        if (id === leadCamera() && $('iPic').dataset.live === '1') paintFrame($('iLive'), bmp);
        bmp.close();
      })
      .catch(() => { /* keep the last frame; the camera state says if the picture is lost */ })
      .finally(() => { cv.dataset.busy = '0'; });
  });
  setTimeout(frameTick, 50);
}

// ---------- paint ----------
function shownIncident() { if (!st.incidents.length) return null; if (st.shown >= st.incidents.length) st.shown = 0; return st.incidents[st.shown]; }
function leadCamera() { const i = shownIncident(); if (!i) return null; const s = (i.signals || []).find(x => x.kind === 'camera' && x.present !== false) || (i.signals || []).find(x => x.kind === 'camera'); return s ? s.device_id : null; }
function spaceName(id) { const s = st.spaces.find(x => x.id === id); return s ? s.name : id; }

function render() {
  const top = st.incidents[0];
  const state = !st.online ? 'offline' : top ? LEVEL_STATE[top.level] || 'caution' : 'normal';
  document.body.dataset.state = state;
  document.body.dataset.unacked = st.incidents.some(i => !i.acknowledged) ? '1' : '0';
  // status words
  const word = $('word'), sub = $('sub');
  if (!st.online) { word.textContent = 'Reconnecting'; sub.textContent = st.lastOk ? 'Last update ' + hhmmss(st.lastOk / 1000) : 'Waiting for the boat'; }
  else if (top) { word.textContent = top.level === 'ALARM' ? 'ALARM' : top.level === 'WARNING' ? 'Warning' : 'Caution'; sub.textContent = top.headline + (st.incidents.length > 1 ? ' and ' + (st.incidents.length - 1) + ' more' : ''); }
  else { word.textContent = 'All normal'; const f = st.faults.filter(x => !x.cleared_ts); sub.textContent = f.length ? f.map(x => x.text).join(' ') : 'Nothing needs you'; }
  document.title = word.textContent + ' · The Yacht Project';
  // demo indicator
  const demo = $('btnDemo'); const running = st.demo && st.demo.scenario;
  demo.classList.toggle('running', !!running); demo.textContent = running ? 'Demo running' : 'Demo'; demo.title = running ? st.demo.scenario_title || '' : '';
  paintSpaces(); paintReadings(); paintIncident(); paintCamStates(); sound();
}

function spaceState(id) {
  const i = st.incidents.find(x => x.space === id);
  if (i) return { s: LEVEL_STATE[i.level] || 'caution', word: i.acknowledged ? (i.level === 'ALARM' ? 'Alarm, acknowledged' : i.level[0] + i.level.slice(1).toLowerCase() + ', acknowledged') : i.headline, inc: i };
  const f = st.faults.find(x => x.space === id && !x.cleared_ts);
  if (f) return { s: 'fault', word: f.kind === 'camera' ? 'Camera fault' : 'Sensor fault' };
  if (!st.online) return { s: 'fault', word: 'Not known' };
  return { s: 'normal', word: 'Normal' };
}
function paintSpaces() {
  for (const s of st.spaces) {
    const x = spaceState(s.id);
    const b = document.querySelector(`.space[data-space="${s.id}"]`); if (b) { b.dataset.s = x.s; b.querySelector('.st').textContent = x.word; }
    const lab = labelEls[s.id]; if (lab) { lab.dataset.s = x.s; lab.lastChild.textContent = x.s === 'normal' ? 'Normal' : x.inc ? (x.inc.hazard ? x.inc.headline : x.word) : x.word; }
    if (scene) scene.setSpace(s.id, x.s, { acknowledged: x.inc ? x.inc.acknowledged : false, hazard: x.inc ? x.inc.hazard : null });
  }
  // fly to a new problem; go back to the whole boat when all is clear
  if (!scene) return;
  const open = new Set(st.incidents.map(i => i.space));
  const fresh = st.incidents.find(i => !st.seenSpaces.has(i.space));
  if (fresh) { st.shown = st.incidents.indexOf(fresh); focusSpace(fresh.space, false); }
  st.seenSpaces = open;
  if (open.size) { clearTimeout(st.backT); st.backT = null; }
  else if (scene.view !== 'overview' && !manualView && !st.backT) st.backT = setTimeout(() => { st.backT = null; if (!st.incidents.length && !manualView) scene.overview(); }, 3000);
}

function paintReadings() {
  const by = Object.fromEntries(st.sensors.map(s => [s.id, s]));
  const load = by['me-load'];
  const eng = $('engine'); eng.textContent = '';
  if (st.engine) { eng.append('Main engine ' + (st.engine.running ? 'running' : 'stopped')); if (load && st.engine.running) { eng.append(', load '); eng.append(el('b', null, fmt(load.value) + ' %')); } }
  document.querySelectorAll('.rd').forEach(li => {
    const s = by[li.dataset.id]; if (!s) return;
    const unit = UNIT[s.unit] || s.unit || '';
    const val = li.querySelector('.val'); val.textContent = fmt(s.value); val.append(el('small', null, unit));
    const flag = li.querySelector('.flag');
    const ss = s.state === 'alarm' ? 'alarm' : s.state === 'unusual' ? 'unusual' : s.state === 'fault' ? 'fault' : 'ok';
    li.dataset.s = ss; flag.textContent = ss === 'alarm' ? 'Past limit' : ss === 'unusual' ? 'Unusual' : ss === 'fault' ? 'Fault' : '';
    // The bar's scale is set once per sensor around its normal value: normal sits near the middle (a little left of
    // it for an upper limit, right of it for a lower one) and the alarm limit, marked in red, near the far end. A
    // reading on its way to the limit then visibly travels towards the mark.
    const d = s.detector || {}, g = li.querySelector('.gauge');
    const lim = d.above != null ? d.above : d.below != null ? d.below : null;
    if (lim == null || s.value == null) { g.hidden = true; return; }
    let span = st.span[s.id];
    if (!span) {
      const ref = s.expected != null ? s.expected : s.value, gap = Math.max(Math.abs(lim - ref), 1e-6);
      span = st.span[s.id] = d.above != null ? [Math.max(0, ref - gap * 0.8), lim + gap * 0.18] : [Math.max(0, lim - gap * 0.18), ref + gap * 0.8];
    }
    const pct = v => Math.max(0, Math.min(100, (v - span[0]) / (span[1] - span[0]) * 100));
    g.hidden = false; g.querySelector('i').style.width = pct(s.value) + '%';
    g.querySelector('b').style.left = pct(lim) + '%';
    g.title = (d.above != null ? 'Alarm above ' : 'Alarm below ') + fmt(lim) + ' ' + unit;
  });
}

function paintIncident() {
  const box = $('incident'); const i = shownIncident();
  if (!i) { box.hidden = true; return; }
  box.hidden = false;
  $('iLevel').textContent = i.level; $('iWhere').textContent = i.space_name || spaceName(i.space);
  $('iCount').textContent = st.incidents.length > 1 ? (st.shown + 1) + ' of ' + st.incidents.length : '';
  $('btnNext').hidden = st.incidents.length < 2;
  $('iHeadline').textContent = i.headline;
  const now = Date.now() / 1000;
  let t = 'Started ' + hhmmss(i.started_ts) + ', ' + ago(now - i.started_ts) + ' ago.';
  if (i.present === false && i.cleared_ts) t += ' No longer detected since ' + hhmm(i.cleared_ts) + '.';
  $('iTime').textContent = t;
  const ol = $('iSteps'); const steps = (i.steps && i.steps.length ? i.steps : [i.do_this_now]).filter(Boolean);
  if (ol.dataset.k !== steps.join('|')) { ol.dataset.k = steps.join('|'); ol.replaceChildren(...steps.map(s => el('li', null, s))); }
  const ul = $('iSignals');
  // what is still happening first; the card shows four lines at most so it never grows down the screen
  const sigs = (i.signals || []).slice().sort((a, b) => (a.present === false) - (b.present === false));
  const MAX_SIG = 4, shownSigs = sigs.length > MAX_SIG ? sigs.slice(0, MAX_SIG - 1) : sigs;
  const rows = shownSigs.map(s => { const li = el('li', s.present === false ? 'past' : null); li.append(el('b', null, s.device_name), ' ' + (s.present === false && s.finding_past ? s.finding_past : s.finding)); return li; });
  if (sigs.length > shownSigs.length) { const rest = sigs.slice(shownSigs.length); const li = el('li', 'more', '+ ' + rest.length + ' more: ' + rest.map(s => s.device_name).join(', ')); rows.push(li); }
  ul.replaceChildren(...rows);
  // picture: the saved snapshot once written, the live camera until then
  const pic = $('iPic'), cap = $('iPicCap'), lead = leadCamera();
  const camName = id => { const c = st.cameras.find(x => x.camera === id); return c ? c.short_name || c.name : 'camera'; };
  const live = $('iLive');
  if (i.evidence && i.evidence.snapshot_url) {
    if (pic.dataset.src !== i.evidence.snapshot_url) { pic.dataset.src = i.evidence.snapshot_url; pic.src = i.evidence.snapshot_url; }
    pic.dataset.live = '0'; cap.textContent = 'Saved picture when the alarm was raised';
    pic.parentElement.hidden = false;
  } else if (lead) { pic.dataset.live = '1'; pic.dataset.src = ''; cap.textContent = camName(lead) + ', now'; pic.parentElement.hidden = false; }
  else { pic.parentElement.hidden = true; }
  pic.hidden = pic.dataset.live === '1'; live.hidden = !pic.hidden;
  pic.alt = cap.textContent; live.setAttribute('aria-label', cap.textContent);
  paintActions(i);
  // acknowledgement
  const ack = $('btnAck'), line = $('iAckLine');
  if (i.acknowledged) { ack.hidden = true; line.textContent = 'Acknowledged by ' + (i.ack_by_name || i.ack_by || 'crew') + (i.ack_ts ? ' at ' + hhmm(i.ack_ts) : '') + '. It stays here until it is closed in the alarm log.'; }
  else { ack.hidden = false; ack.disabled = false; ack.textContent = st.token ? 'Acknowledge' : 'Sign in to acknowledge'; line.textContent = ''; }
}

function paintCams() {
  const grid = $('cams'); const order = st.spaces.map(s => s.id);
  const cams = st.cameras.slice().sort((a, b) => order.indexOf(a.space) - order.indexOf(b.space));
  const have = new Set([...grid.children].map(c => c.dataset.cam));
  if (cams.length !== have.size || cams.some(c => !have.has(c.camera))) {
    grid.replaceChildren(...cams.map(c => {
      const f = el('figure', 'cam'); f.dataset.cam = c.camera; f.dataset.space = c.space;
      const img = el('canvas'); img.dataset.cam = c.camera; img.setAttribute('role', 'img'); img.setAttribute('aria-label', c.short_name || c.name);
      const cap = el('figcaption'); cap.append(el('span', 'nm', (c.short_name || c.name).replace(/ camera$/i, '')), el('span', 'src'));   // the tile is a camera; the word adds nothing
      f.append(img, cap); f.addEventListener('click', () => focusSpace(c.space, true)); return f;
    }));
  }
  for (const c of cams) {
    const f = grid.querySelector(`[data-cam="${c.camera}"]`); if (!f) continue;
    const src = c.source || {}; const chip = f.querySelector('.src');
    if (!chip.firstChild) chip.append(el('i', 'rec'), 'LIVE'); f.title = (c.name || '') + (src.title ? ' · ' + src.title : '');
    let gone = f.querySelector('.gone');
    const word = { lost: 'No picture', dark: 'Picture dark', frozen: 'Picture frozen' }[c.state];
    f.dataset.badN = word ? (+f.dataset.badN || 0) + 1 : 0;
    const bad = +f.dataset.badN >= 2 ? word : null;
    if (bad && !gone) { gone = el('div', 'gone'); f.insertBefore(gone, f.querySelector('figcaption')); }
    if (gone) { if (bad) gone.textContent = bad; else gone.remove(); }
  }
  paintCamStates();
}
function paintCamStates() {
  const lead = leadCamera();
  document.querySelectorAll('.cam').forEach(f => {
    const i = st.incidents.find(x => x.space === f.dataset.space);
    const sig = i && (i.signals || []).find(s => s.device_id === f.dataset.cam);
    f.dataset.s = sig ? (LEVEL_STATE[sig.level] || 'caution') : 'normal';
    f.classList.toggle('lead', f.dataset.cam === lead);
  });
  // tiles keep their places (a watchkeeper learns where each camera is); the lead one is framed, the rest dim a little
  document.querySelector('.cams').classList.toggle('focus', !!lead && !!document.querySelector('.cam.lead'));
}

// ---------- actions: what the boat can do about it, and who may allow it ----------
// The governor decides. The screen only asks it and shows its answer: allowed (a simulated actuator runs and the
// engine model responds), refused with its reason (for example only one independent sensor sees the hazard), or
// waiting for a person whose role may approve that level. Nothing here can make an action happen by itself.
function opName(id) { const o = st.vessel && (st.vessel.operators || []).find(x => x.id === id); return o ? o.name : id; }
function myRole() { const o = st.vessel && (st.vessel.operators || []).find(x => x.id === st.op); return st.token && o ? o : null; }
function rolesFor(level) { return ((st.gov && st.gov.approver_roles) || {})[level] || []; }
function rolesText(level) { return rolesFor(level).map(r => ROLE_NAME[r] || r).join(', ').replace(/, ([^,]*)$/, ' or $1'); }
function paintActions(i) {
  const ul = $('iActs'), who = $('iWho'); const g = st.gov; const me = myRole();
  who.textContent = me ? '· ' + me.name : '';
  if (!g) { ul.replaceChildren(el('li', 'note', 'Loading what the boat can do…')); return; }
  const mine = (g.recent || []).filter(a => (i.alert_ids || []).includes(a.alert_id));
  const latest = {}; for (const a of mine) if (!latest[a.action] || a.created_ts > latest[a.action].created_ts) latest[a.action] = a;
  for (const p of g.pending || []) if (latest[p.action] && latest[p.action].id === p.id) latest[p.action] = { ...latest[p.action], ...p };
  const cat = g.catalogue || {};
  const offered = Object.entries(cat).filter(([, s]) => s.impact !== 'advisory' && s.hazards !== '*' && (s.hazards || []).includes(i.hazard));
  const auto = mine.filter(a => a.proposer && !a.proposer.startsWith('operator:') && ['allowed', 'executed'].includes(a.state)).map(a => a.label);
  const rows = [];
  if (st.actMsg && Date.now() < st.actMsg.until) { const t = st.actMsg.text; rows.push({ k: 'msg:' + t, node: () => el('li', 'msg', t) }); }
  if (auto.length) rows.push({ k: 'auto', node: () => el('li', 'done', 'Done automatically: ' + [...new Set(auto)].join('; ') + '.') });
  if (!offered.length) rows.push({ k: 'none:' + i.hazard, node: () => el('li', 'note', i.hazard === 'telemetry_anomaly'
    ? 'An early warning from the readings, not a confirmed hazard: no equipment action yet. Watch the trend; actions appear if it is confirmed.'
    : 'No equipment action for this kind of incident. Follow the steps above.') });
  for (const [key, spec] of offered) {
    const a = latest[key]; const level = spec.impact;
    const can = me && rolesFor(level).includes(me.role);
    const sig = [key, a ? a.id + a.state + a.reason_code : '-', me ? me.id : '-', st.busy.has(key)].join('|');
    rows.push({ k: sig, node: () => {
      const li = el('li', 'act'); li.dataset.level = level;
      const txt = el('div', 'what'); txt.append(el('b', null, spec.label));
      const need = level === 'notify' ? 'Any signed-in crew' : level === 'critical' ? rolesText(level) + ', approved and confirmed' : rolesText(level) + ' approves';
      const stateLine = el('span', 'state');
      const btns = el('div', 'btns');
      const btn = (label, fn, cls) => { const b = el('button', 'abtn' + (cls ? ' ' + cls : ''), label); b.type = 'button'; b.disabled = st.busy.has(key); b.addEventListener('click', fn); btns.append(b); };
      if (!a || ['refused', 'expired'].includes(a.state)) {
        if (a) { stateLine.textContent = a.reason_code === 'operator_rejected' ? a.reason : a.state === 'expired' ? 'Nobody approved it in time.' : 'Refused by the safety check: ' + a.reason; li.classList.add('no'); }
        else stateLine.textContent = need + '.';
        btn(a ? 'Ask again' : 'Request', () => requestAction(i, key));
      } else if (a.state === 'pending_approval') {
        const confirm = a.reason_code === 'awaiting_confirmation';
        const asker = a.proposer && a.proposer.startsWith('operator:') ? 'Asked by ' + opName(a.proposer.slice(9)) + '. ' : '';
        stateLine.append(asker + (confirm ? 'Approved; waiting for the same person to confirm. ' : 'Waiting for ' + rolesText(level) + ' to approve. '), el('span', 'exp'));
        stateLine.lastChild.dataset.exp = a.expires_ts || '';
        li.classList.add('wait');
        const askedByMe = me && a.proposer === 'operator:' + me.id;
        if (askedByMe) { stateLine.firstChild.textContent = 'You asked; a second person (' + rolesText(level) + ') must approve. '; btn('Withdraw', () => answerAction(a, 'reject', key)); }
        else if (can && (!confirm || a.approved_by === me.id)) { btn(confirm ? 'Confirm' : 'Approve', () => answerAction(a, confirm ? 'confirm' : 'approve', key), 'go'); btn('Reject', () => answerAction(a, 'reject', key)); }
        else if (!me) btn('Sign in to approve', () => askSignIn(render));
      } else if (['allowed', 'executed'].includes(a.state)) {
        li.classList.add('ok'); stateLine.textContent = 'Done ' + hhmm(a.updated_ts || a.created_ts) + ' by the (simulated) actuator' + (a.proposer && a.proposer.startsWith('operator:') ? ', asked by ' + opName(a.proposer.slice(9)) : '') + '.';
      } else stateLine.textContent = a.reason || a.state;
      txt.append(stateLine); li.append(txt, btns); return li;
    } });
  }
  const key = rows.map(r => r.k).join('#');
  if (ul.dataset.k !== key) { ul.dataset.k = key; ul.replaceChildren(...rows.map(r => r.node())); }
  const now = Date.now() / 1000;
  ul.querySelectorAll('.exp').forEach(s => { const e = +s.dataset.exp; s.textContent = e ? 'Expires in ' + Math.max(0, Math.round(e - now)) + ' s.' : ''; });
}
function say(text) { st.actMsg = { text, until: Date.now() + 8000 }; render(); }
async function requestAction(i, key) {
  if (!st.token) { askSignIn(() => requestAction(i, key)); return; }
  st.busy.add(key); render();
  try {
    await api('/api/governor/actions', { method: 'POST', auth: true, body: { action: key, hazard: i.hazard, space: i.space, alert_id: i.lead_alert_id, rationale: 'Requested from the control-room screen' } });
    st.gov = await api('/api/governor/actions?limit=60');
  } catch (err) { say('Request not sent: ' + err.message); }
  st.busy.delete(key); render();
}
async function answerAction(a, kind, key) {
  st.busy.add(key); render();
  try {
    const r = await api('/api/governor/actions/' + encodeURIComponent(a.id) + '/' + kind, { method: 'POST', auth: true, body: {} });
    if (r.approval && !r.approval.counted) say('Your answer did not count: ' + String(r.approval.reason || '').replace(/_/g, ' ') + '.');
    st.gov = await api('/api/governor/actions?limit=60');
  } catch (err) { say('Not recorded: ' + err.message); }
  st.busy.delete(key); render();
}

// ---------- sound: two tones for an alarm nobody has acknowledged ----------
let actx = null, lastBeep = 0;
function beep(f, t0, dur) { const o = actx.createOscillator(), g = actx.createGain(); o.frequency.value = f; o.type = 'sine'; g.gain.setValueAtTime(0.0001, t0); g.gain.exponentialRampToValueAtTime(0.25, t0 + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t0 + dur); o.connect(g).connect(actx.destination); o.start(t0); o.stop(t0 + dur + 0.05); }
function sound() {
  if (!st.sound || !actx) return;
  const un = st.incidents.filter(i => !i.acknowledged); if (!un.length) return;
  const alarm = un.some(i => i.level === 'ALARM'), every = alarm ? 2500 : 10000, now = Date.now();
  if (now - lastBeep < every) return; lastBeep = now;
  const t = actx.currentTime; if (alarm) { beep(880, t, 0.25); beep(660, t + 0.3, 0.25); } else beep(660, t, 0.3);
}
$('btnSound').addEventListener('click', () => {
  st.sound = !st.sound; if (st.sound && !actx) actx = new (window.AudioContext || window.webkitAudioContext)();
  if (actx && actx.state === 'suspended') actx.resume();
  $('btnSound').setAttribute('aria-pressed', String(st.sound)); $('btnSound').textContent = st.sound ? 'Sound on' : 'Sound off';
});

// ---------- day / night ----------
$('btnLook').addEventListener('click', () => { if (!scene) return; const next = scene.look === 'day' ? 'night' : 'day'; scene.setLook(next); $('btnLook').textContent = next === 'day' ? 'Night' : 'Day'; });

// ---------- sign-in ----------
function paintUser() {
  const o = st.vessel && (st.vessel.operators || []).find(x => x.id === st.op);
  $('btnUser').textContent = st.token && o ? o.name + ' · Sign out' : 'Sign in';
}
function signOut() { if (st.token) fetch('/api/session', { method: 'DELETE', headers: { Authorization: 'Bearer ' + st.token } }).catch(() => {}); st.token = null; st.op = null; sessionStorage.removeItem('yw.tok'); sessionStorage.removeItem('yw.op'); paintUser(); render(); }
function askSignIn(then) { st.pending = then || null; $('signErr').textContent = ''; $('pin').value = ''; $('dlgSign').showModal(); const first = $('ops').querySelector('[aria-checked="true"]') || $('ops').querySelector('.op'); if (first) first.click(); }
$('btnUser').addEventListener('click', () => st.token ? signOut() : askSignIn());
$('signCancel').addEventListener('click', () => { st.pending = null; $('dlgSign').close(); });
$('formSign').addEventListener('submit', async e => {
  e.preventDefault();
  const op = ($('ops').querySelector('[aria-checked="true"]') || {}).dataset?.op; const pin = $('pin').value.trim();
  if (!op || !pin) { $('signErr').textContent = 'Choose who you are and enter your PIN.'; return; }
  try {
    const r = await api('/api/session', { method: 'POST', body: { operator: op, pin } });
    st.token = r.token; st.op = r.operator; sessionStorage.setItem('yw.tok', st.token); sessionStorage.setItem('yw.op', st.op);
    $('dlgSign').close(); paintUser(); render(); const then = st.pending; st.pending = null; if (then) then();
  } catch (err) { $('signErr').textContent = err.status === 429 ? 'Too many wrong PINs. Wait a minute.' : 'That PIN was not accepted.'; $('pin').select(); }
});

// ---------- acknowledge ----------
async function acknowledge() {
  const i = shownIncident(); if (!i) return;
  if (!st.token) { askSignIn(acknowledge); return; }
  const b = $('btnAck'); b.disabled = true; b.textContent = 'Acknowledging';
  try { const r = await api('/api/incidents/' + encodeURIComponent(i.space) + '/acknowledge', { method: 'POST', body: {}, auth: true }); Object.assign(i, r); render(); }
  catch (err) { b.disabled = false; $('iAckLine').textContent = err.status === 401 ? 'Signed out. Sign in again.' : 'Not acknowledged: ' + err.message; }
}
$('btnAck').addEventListener('click', acknowledge);
$('btnNext').addEventListener('click', () => { st.shown = (st.shown + 1) % st.incidents.length; const i = shownIncident(); if (i) focusSpace(i.space, false); render(); });

// ---------- demo ----------
let script = null;
async function openDemo() {
  if (!st.token) { askSignIn(openDemo); return; }
  $('demoErr').textContent = '';
  if (!script) { try { script = await api('/api/demo/script'); } catch { $('demoErr').textContent = 'Could not load the demo script.'; script = []; } }
  const ol = $('demoSteps');
  ol.replaceChildren(...script.filter(s => s.scenario && s.scenario !== 'reset').map(s => {
    const li = el('li'), b = el('button'); b.type = 'button'; b.dataset.sc = s.scenario;
    b.append(el('b', null, s.title), el('span', null, s.say));
    b.setAttribute('aria-current', String(!!(st.demo && st.demo.scenario === s.scenario)));
    b.addEventListener('click', () => runScenario(s.scenario)); li.append(b); return li;
  }));
  $('dlgDemo').showModal();
}
async function runScenario(name) {
  $('demoErr').textContent = '';
  try {
    await api('/api/demo/' + encodeURIComponent(name), { method: 'POST', body: {}, auth: true });
    $('dlgDemo').close();
    if (name === 'reset') { manualView = false; st.shown = 0; if (scene) scene.overview(); }
    tick();
  } catch (err) { $('demoErr').textContent = err.status === 401 ? 'Signed out. Sign in again.' : err.message; }
}
$('btnDemo').addEventListener('click', openDemo);
$('demoClose').addEventListener('click', () => $('dlgDemo').close());
$('demoReset').addEventListener('click', () => runScenario('reset'));


// ---------- ask: read-only questions answered from the procedures and the live state (POST /api/ask) ----------
// The answer's [id] markers become numbers that point into the source list under it. Text is set with
// textContent only: the answer and the passages are data, never markup.
const HAZARD_WORD = { fire: 'fire', smoke: 'smoke', leak: 'leak', overheating: 'overheating', low_oil_pressure: 'low oil pressure' };
function askSuggestions() {
  const out = [];
  const i = shownIncident();
  if (i) {
    out.push('Why is this an alarm?', 'Which sensors agree?');
    if (HAZARD_WORD[i.hazard]) out.push('What should I do first about the ' + HAZARD_WORD[i.hazard] + '?');
  }
  const odd = st.sensors.find(s => s.state === 'unusual' || s.state === 'alarm');
  if (odd) out.push('What does the ' + (odd.short_name || odd.name).toLowerCase() + ' reading mean?');
  if (!i) out.push('Is anything wrong right now?', 'What does the bilge reading mean?', 'What do I do if there is a fire in the engine room?');
  return [...new Set(out)].slice(0, 4);
}
function openAsk() {
  $('askErr').textContent = '';
  $('askSuggest').replaceChildren(...askSuggestions().map(q => {
    const b = el('button', 'sugg', q); b.type = 'button';
    b.addEventListener('click', () => { $('askQ').value = q; sendAsk(); });
    return b;
  }));
  $('dlgAsk').showModal();
  $('askQ').focus(); $('askQ').select();
}
function paintAnswer(r) {
  const order = (r.citations || []).map(c => c.id);
  const p = $('askAnswer'); p.replaceChildren();
  // keep every [id] that is in the list as a numbered reference; the backend has already dropped the others
  for (const part of String(r.answer || '').split(/(\[[\w.\-:]+\])/)) {
    const m = /^\[([\w.\-:]+)\]$/.exec(part);
    const n = m ? order.indexOf(m[1]) : -1;
    if (m && n >= 0) { const s = el('sup', 'cref', String(n + 1)); s.title = r.citations[n].title; p.append(s); }
    else if (!m) p.append(part);
  }
  $('askMode').textContent = (r.mode === 'model'
    ? 'Written by the ' + (r.model_source === 'cloud' ? 'cloud' : 'on-board') + ' language model from the sources below'
    : 'Put together from the live data and the procedures (no language model)') + ' · ' + (r.took_ms ?? '–') + ' ms';
  $('askCites').replaceChildren(...(r.citations || []).map(c => {
    const li = el('li');
    const head = el('div', 'chead');
    head.append(el('b', null, c.title), el('span', 'ckind', c.kind === 'passage' ? 'procedure' : 'live'));
    if (c.source) head.append(el('span', 'csrc', c.source));
    li.append(head);
    if (c.snippet) li.append(el('q', null, c.snippet));
    return li;
  }));
  $('askOut').hidden = false;
}
async function sendAsk() {
  const q = $('askQ').value.trim();
  if (!q) { $('askQ').focus(); return; }
  const go = $('askGo'); if (go.disabled) return;
  go.disabled = true; go.textContent = 'Asking…'; $('askErr').textContent = '';
  try { paintAnswer(await api('/api/ask', { method: 'POST', body: { question: q } })); }
  catch (err) { $('askErr').textContent = err.status === 422 ? 'Ask in at most 500 characters.' : err.status === 429 ? err.message : 'No answer just now. Try again.'; }
  finally { go.disabled = false; go.textContent = 'Ask'; }
}
$('btnAsk').addEventListener('click', openAsk);
$('formAsk').addEventListener('submit', e => { e.preventDefault(); sendAsk(); });
$('askClose').addEventListener('click', () => $('dlgAsk').close());

boot();
