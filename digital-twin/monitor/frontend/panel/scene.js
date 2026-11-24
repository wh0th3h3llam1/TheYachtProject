// The control screen's 3D view: the landing page's yacht at anchor on a live sea, with the three monitored
// compartments drawn inside it. Normal: the whole boat, solid, slowly turning. A problem: the hull turns to
// glass, the compartment lights up in the alarm colour and the camera flies to it.
// The compartment positions are an illustration chosen for this hull; the API has no layout data.
import { THREE, makeOceanWorld2 } from './ocean.js';

// x runs stern (-12) to bow (+12), y up from the waterline, z to starboard.
const ZONES = {
  engine_room:    { c: [-6.6, 0.85, 0],  s: [5.2, 2.5, 3.6], view: { az: 0.5, el: 0.34, r: 40 } },
  generator_room: { c: [-2.2, 0.85, 0],  s: [2.8, 2.5, 3.9], view: { az: 0.3, el: 0.34, r: 38 } },
  berth:          { c: [-10.9, 2.85, 0], s: [2.1, 1.0, 3.8], view: { az: -0.95, el: 0.38, r: 38 } },
};
const STATE_RGB = {
  normal: [0.55, 0.9, 0.8], caution: [1.0, 0.8, 0.3], warning: [1.0, 0.6, 0.12],
  alarm: [1.0, 0.24, 0.16], fault: [0.62, 0.66, 0.7],
};
const OVERVIEW = { target: [-1.2, 1.6, 0], az: 0.62, el: 0.19, r: 38 };
const LOOKS = {
  day:   { sunElev: 26, sunAzim: 128, night: 0, glow: 0, exposure: 0.5 },
  night: { sunElev: -7, sunAzim: 262, night: 0.88, glow: 1, exposure: 0.55 },
};

export function createScene(canvas, opts = {}) {
  const probe = document.createElement('canvas');
  const pgl = probe.getContext('webgl2') || probe.getContext('webgl');
  if (!pgl) throw new Error('webgl-unavailable');
  // A browser with graphics acceleration off draws WebGL on the CPU ("Microsoft Basic Render Driver", SwiftShader,
  // llvmpipe). Then: no antialiasing, a much lower render resolution and at most 15 pictures a second, so the
  // alarms and cameras stay responsive.
  const info = pgl.getExtension('WEBGL_debug_renderer_info');
  const gpuName = String(info ? pgl.getParameter(info.UNMASKED_RENDERER_WEBGL) : pgl.getParameter(pgl.RENDERER));
  const software = /basic render|swiftshader|llvmpipe|software/i.test(gpuName);
  if (software) console.warn('3D view: no graphics acceleration (' + gpuName + '); running in reduced quality');

  const renderer = new THREE.WebGLRenderer({ canvas, antialias: !software, powerPreference: 'high-performance' });
  const DPR_MAX = software ? 0.6 : Math.min(devicePixelRatio || 1, 1.25), DPR_MIN = software ? 0.35 : 0.65;
  let dpr = software ? 0.45 : DPR_MAX; renderer.setPixelRatio(dpr);
  let lastDraw = 0;
  const W = makeOceanWorld2(THREE, renderer, { amp: 0.2, fov: 30 });
  const S = W.S, Y = W.Y;
  Object.assign(S, LOOKS.day, { speed: 0, warn: 0, halo: 0.16, xray: 0, haloRGB: STATE_RGB.normal.slice() });

  // ---- machinery that only shows through the glass hull: two generator sets ----
  const gen = new THREE.Group();
  for (const z of [0.95, -0.95]) {
    const block = new THREE.Mesh(new THREE.BoxGeometry(1.6, 0.8, 0.8), Y.iron); block.position.set(-2.2, 0.1, z); gen.add(block);
    const alt = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.34, 0.6, 20), Y.iron); alt.rotation.z = Math.PI / 2; alt.position.set(-1.1, 0.1, z); gen.add(alt);
  }
  gen.position.y = 0.5; gen.visible = false; Y.yacht.add(gen);

  // ---- the compartments ----
  const ember = (() => { const c = document.createElement('canvas'); c.width = c.height = 128; const g = c.getContext('2d'); const r = g.createRadialGradient(64, 64, 0, 64, 64, 64); r.addColorStop(0, 'rgba(255,225,170,1)'); r.addColorStop(.2, 'rgba(255,150,50,.9)'); r.addColorStop(.55, 'rgba(255,90,20,.25)'); r.addColorStop(1, 'rgba(255,60,0,0)'); g.fillStyle = r; g.fillRect(0, 0, 128, 128); return new THREE.CanvasTexture(c); })();
  const zones = {};
  for (const [id, z] of Object.entries(ZONES)) {
    const geo = new THREE.BoxGeometry(...z.s);
    const u = { uCol: { value: new THREE.Color() }, uO: { value: 0 } };
    const fill = new THREE.Mesh(geo, new THREE.ShaderMaterial({
      uniforms: u, transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
      vertexShader: `varying vec3 vN; varying vec3 vV; void main(){ vec4 w = modelMatrix * vec4(position, 1.); vN = normalize(mat3(modelMatrix) * normal); vV = normalize(cameraPosition - w.xyz); gl_Position = projectionMatrix * viewMatrix * w; }`,
      fragmentShader: `uniform vec3 uCol; uniform float uO; varying vec3 vN; varying vec3 vV; void main(){ float f = pow(1. - abs(dot(vN, vV)), 1.6); gl_FragColor = vec4(uCol * (1.2 + f), uO * (.22 + .6 * f)); }`,
    }));
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geo), new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0, toneMapped: false, depthWrite: false }));
    const light = new THREE.PointLight(0xff5a2a, 0, 9, 1.6);
    const spark = new THREE.Sprite(new THREE.SpriteMaterial({ map: ember, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, opacity: 0, toneMapped: false }));
    spark.scale.setScalar(2.4);
    const g = new THREE.Group(); g.position.set(...z.c); g.add(fill, edges, light, spark); g.renderOrder = 5;
    fill.renderOrder = 6; edges.renderOrder = 7;
    Y.yacht.add(g);
    zones[id] = { g, u, edges, light, spark, state: 'normal', ack: false, hazard: null, o: 0, hover: 0 };
  }

  // ---- camera rig: a damped orbit around a target ----
  const cam = { target: new THREE.Vector3(...OVERVIEW.target), az: OVERVIEW.az, el: OVERVIEW.el, r: OVERVIEW.r };
  const goal = { target: cam.target.clone(), az: cam.az, el: cam.el, r: cam.r };
  const user = { az: 0, el: 0, r: 1 };
  let view = 'overview', reduced = !!opts.reducedMotion, look = 'day', idleSpin = 0, swayT = 0;
  const lookGoal = { ...LOOKS.day };

  function setGoalFor(v) {
    if (v === 'overview') { goal.target.set(...OVERVIEW.target); goal.az = OVERVIEW.az; goal.el = OVERVIEW.el; goal.r = OVERVIEW.r; }
    else { const z = ZONES[v]; const p = new THREE.Vector3(...z.c); Y.yacht.localToWorld(p); p.y += 3.2; goal.target.copy(p); goal.az = z.view.az; goal.el = z.view.el; goal.r = z.view.r; }
  }
  function go(v) {
    if (v !== 'overview' && !ZONES[v]) return false;
    user.az = 0; user.el = 0; user.r = 1;
    if (v !== view) { view = v; opts.onViewChange && opts.onViewChange(v); }
    setGoalFor(v); return true;
  }

  // the compartment under a pointer position, or null
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  let hovered = null;
  function pick(e) {
    const r = canvas.getBoundingClientRect(); ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, W.camera);
    const hits = ray.intersectObjects(Object.values(zones).map(z => z.g.children[0]), false);
    return hits.length ? Object.keys(zones).find(k => zones[k].g.children[0] === hits[0].object) : null;
  }

  // drag to turn, wheel to zoom a little; the next fly-to clears it
  let drag = null;
  canvas.addEventListener('pointerdown', e => { drag = { x: e.clientX, y: e.clientY, moved: 0 }; canvas.setPointerCapture(e.pointerId); });
  canvas.addEventListener('pointermove', e => {
    if (!drag) {   // hovering: which compartment is under the pointer (its tag appears and can be clicked)
      const id = pick(e); canvas.style.cursor = id ? 'pointer' : '';
      if (id !== hovered) { hovered = id; opts.onHover && opts.onHover(id); }
      return;
    } const dx = e.clientX - drag.x, dy = e.clientY - drag.y; drag.x = e.clientX; drag.y = e.clientY; drag.moved += Math.abs(dx) + Math.abs(dy);
    user.az -= dx * 0.005; user.el = Math.max(-0.12, Math.min(0.9, user.el + dy * 0.004));
  });
  canvas.addEventListener('pointerup', () => { drag = null; });
  canvas.addEventListener('pointerleave', () => { if (!drag && hovered) { hovered = null; canvas.style.cursor = ''; opts.onHover && opts.onHover(null); } });
  canvas.addEventListener('wheel', e => { e.preventDefault(); user.r = Math.max(0.6, Math.min(1.4, user.r * (1 + Math.sign(e.deltaY) * 0.08))); }, { passive: false });

  // ---- per-frame ----
  const clock = new THREE.Clock(); const tmp = new THREE.Vector3(); const wp = new THREE.Vector3();
  let Wd = 0, Hd = 0, acc = 0, n = 0, running = true;
  function resize() {
    const r = canvas.getBoundingClientRect(); Wd = Math.max(1, r.width); Hd = Math.max(1, r.height);
    renderer.setSize(Wd, Hd, false); W.camera.aspect = Wd / Hd; W.camera.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize); ro.observe(canvas); resize();

  S.beforeRender = () => { gen.visible = Y.engine.visible; Y.coolant.visible = Y.engine.visible && zones.engine_room.hazard === 'overheating'; };

  function frame(now) {
    if (!running) return;
    if (software && now - lastDraw < 66) { requestAnimationFrame(frame); return; }
    lastDraw = now;
    const dt = Math.min(0.1, clock.getDelta()), t = clock.elapsedTime;
    const k = reduced ? 1 : 1 - Math.exp(-dt * 1.9);
    // the focused compartment rides with the boat
    if (view !== 'overview') setGoalFor(view);
    if (view === 'overview' && !reduced && !drag) { swayT += dt; idleSpin = Math.sin(swayT * 0.04) * 0.45; } else idleSpin *= 1 - Math.min(1, dt * 0.8);
    cam.target.lerp(goal.target, k);
    let dAz = (goal.az + user.az + idleSpin) - cam.az; dAz = Math.atan2(Math.sin(dAz), Math.cos(dAz)); cam.az += dAz * k;
    cam.el += (Math.max(0.03, goal.el + user.el) - cam.el) * k; cam.r += (goal.r * user.r - cam.r) * k;
    tmp.set(Math.sin(cam.az) * Math.cos(cam.el), Math.sin(cam.el), Math.cos(cam.az) * Math.cos(cam.el)).multiplyScalar(cam.r).add(cam.target);
    tmp.y = Math.max(tmp.y, 1.2);
    W.camera.position.copy(tmp); W.camera.lookAt(cam.target);

    // light and weather follow the chosen look
    for (const key of Object.keys(lookGoal)) S[key] += (lookGoal[key] - S[key]) * (reduced ? 1 : 1 - Math.exp(-dt * 1.2));

    // worst state on board drives the glass hull and the ring on the water
    let worst = 'normal', anyOpen = false;
    const rank = { normal: 0, fault: 1, caution: 2, warning: 3, alarm: 4 };
    for (const z of Object.values(zones)) if (rank[z.state] > rank[worst]) worst = z.state;
    anyOpen = worst !== 'normal' && worst !== 'fault';
    const xrGoal = anyOpen && view !== 'overview' ? 0.86 : anyOpen ? 0.55 : 0;
    S.xray += (xrGoal - S.xray) * (reduced ? 1 : 1 - Math.exp(-dt * 2.2));
    const hc = STATE_RGB[worst];
    for (let i = 0; i < 3; i++) S.haloRGB[i] += (hc[i] - S.haloRGB[i]) * (1 - Math.exp(-dt * 2));
    S.halo += ((anyOpen ? 0.5 : 0.16) - S.halo) * (1 - Math.exp(-dt * 2));
    S.warn += ((worst === 'alarm' ? 1 : 0) - S.warn) * (1 - Math.exp(-dt * 2));

    for (const [id, z] of Object.entries(zones)) {
      const active = z.state !== 'normal';
      const pulse = active && !z.ack && !reduced ? 0.65 + 0.35 * Math.sin(t * 5.2) : 1;
      const want = active ? (z.state === 'fault' ? 0.5 : 1) : (view === id ? 0.35 : z.hover * 0.5);
      z.o += (want - z.o) * (1 - Math.exp(-dt * 4));
      const rgb = STATE_RGB[active ? z.state : 'normal'];
      z.u.uCol.value.setRGB(rgb[0], rgb[1], rgb[2]); z.u.uO.value = z.o * pulse * (active ? 1 : 0.45);
      z.edges.material.color.setRGB(rgb[0], rgb[1], rgb[2]); z.edges.material.opacity = Math.min(1, z.o * (active ? 1 : 0.8));
      const hot = active && (z.hazard === 'fire' || z.hazard === 'smoke' || z.hazard === 'overheating');
      const flick = reduced ? 1 : 0.75 + 0.25 * Math.sin(t * 11.3) * Math.sin(t * 7.1);
      z.light.color.setRGB(rgb[0], rgb[1] * 0.8, rgb[2] * 0.6);
      z.light.intensity = (active && z.state !== 'fault' ? 10 : 0) * z.o * flick;
      z.spark.material.opacity = (hot ? 0.9 : 0) * z.o * flick;
      // where the compartment is on screen, for the HTML label
      z.g.getWorldPosition(wp); wp.y += ZONES[id].s[1] / 2 + 0.25; wp.project(W.camera);
      z.sx = (wp.x * 0.5 + 0.5) * Wd; z.sy = (-wp.y * 0.5 + 0.5) * Hd; z.onScreen = wp.z < 1 && Math.abs(wp.x) < 1.05 && Math.abs(wp.y) < 1.05;
    }
    if (opts.onLabels) opts.onLabels(Object.entries(zones).map(([id, z]) => ({ id, x: z.sx, y: z.sy, visible: z.onScreen })));

    W.update(reduced ? dt * 0.25 : dt);
    // keep the frame time in budget on a laptop GPU
    acc += dt; n++;
    if (software) { acc = 0; n = 0; }   // fixed low resolution; frame time there is the 15-a-second cap, not the GPU
    if (acc > 1) { const ms = acc / n * 1000; acc = 0; n = 0; const next = ms > 24 ? Math.max(DPR_MIN, dpr - 0.15) : ms < 14 ? Math.min(DPR_MAX, dpr + 0.1) : dpr; if (Math.abs(next - dpr) > 0.01) { dpr = next; renderer.setPixelRatio(dpr); resize(); } }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
  const quality = { software, gpu: gpuName };

  // click a compartment in the picture
  canvas.addEventListener('click', e => {
    if (drag && drag.moved > 6) return;
    const id = pick(e);
    if (id) opts.onSpaceClick && opts.onSpaceClick(id); else opts.onEmptyClick && opts.onEmptyClick();
  });

  return {
    quality,
    get view() { return view; },
    focus: id => go(id),
    overview: () => go('overview'),
    setSpace(id, state, { acknowledged = false, hazard = null } = {}) {
      const z = zones[id]; if (!z) return false; z.state = STATE_RGB[state] ? state : 'normal'; z.ack = !!acknowledged; z.hazard = hazard; return true;
    },
    setHover(id) { for (const [k, z] of Object.entries(zones)) z.hover = k === id ? 1 : 0; },
    setLook(name) { if (!LOOKS[name]) return; look = name; Object.assign(lookGoal, LOOKS[name]); },
    get look() { return look; },
    setReducedMotion(v) { reduced = !!v; },
    dispose() { running = false; ro.disconnect(); renderer.dispose(); },
  };
}
