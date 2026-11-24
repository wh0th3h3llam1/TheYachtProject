// Yacht and ocean engine, taken from the original 3D landing page (web/about.html) so the control screen
// shows the same boat. Vendored three.js only: nothing is loaded from the internet.
import * as THREE from 'three';
import { Sky } from '/vendor/addons/Sky.js';
// Needs THREE, Water, Sky in scope. X runs stern (-12) to bow (+12), Y up, waterline y = 0, +Z is starboard.
// Silhouette follows the reference renders: raked knife bow, flared bow flank with a diagonal crease,
// three stacked decks with elliptical noses and curved, terraced aft ends, an "eye" wheelhouse dome,
// a wide radar arch, a lattice foremast, tenders on the upper foredeck and two octagonal spa pools.
const YS = (a, b, x) => { const t = Math.min(1, Math.max(0, (x - a) / (b - a))); return t * t * (3 - 2 * t); };
const HULL = {
  L: 24, X0: -12,
  beam: t => { let b = t < 0.45 ? 2.42 : 2.42 * Math.pow(Math.max(0, 1 - Math.pow((t - 0.45) / 0.55, 2)), 0.8); if (t < 0.05) b *= 0.9 + 0.1 * Math.sin(t / 0.05 * Math.PI / 2); return b; },
  sheer: t => 2.25 + 0.75 * Math.pow(t, 2.2),
  keel: t => -0.95 + 3.95 * Math.pow(YS(0.8, 1, t), 1.7) + 0.35 * Math.pow(Math.max(0, 1 - t / 0.1), 2)
};
HULL.at = x => (x - HULL.X0) / HULL.L;
HULL.section = (t, s) => {
  const b = HULL.beam(t), k = HULL.keel(t), h = HULL.sheer(t);
  const flare = 0.32 * YS(0.42, 0.92, t) * b;
  const cw = Math.max(0.001, 0.9 * b - flare); const cy = Math.min(k + cw * (0.1 + 0.22 * YS(0.25, 0.85, t)), h - 0.25);
  if (s < 0.34) { const u = s / 0.34; return { w: cw * u, y: k + (cy - k) * Math.pow(u, 1.1) }; }
  const u = (s - 0.34) / 0.66; return { w: cw + (b - cw) * Math.sin(u * Math.PI / 2), y: cy + (h - cy) * u };
};
const SDF = `float rbox(vec2 p, vec2 b, float r){ vec2 q = abs(p) - b + r; return length(max(q, 0.)) + min(max(q.x, q.y), 0.) - r; }
float fill(float d){ return 1. - smoothstep(-.006, .006, d); }`;

function paintMaterial(THREE, opts, paintGLSL, key, glowU) {
  const m = new THREE.MeshPhysicalMaterial(Object.assign({ color: 0xffffff, roughness: 0.3, clearcoat: 1, clearcoatRoughness: 0.08, envMapIntensity: 1 }, opts));
  m.onBeforeCompile = sh => {
    sh.uniforms.uGlow = glowU;
    sh.vertexShader = sh.vertexShader.replace('#include <common>', '#include <common>\nvarying vec3 vLp;').replace('#include <begin_vertex>', '#include <begin_vertex>\nvLp = position;');
    sh.fragmentShader = sh.fragmentShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vLp; uniform float uGlow;\n' + SDF + paintGLSL)
      .replace('#include <color_fragment>', '#include <color_fragment>\nfloat gl = 0.; diffuseColor.rgb = paint(vLp, gl);')
      .replace('#include <roughnessmap_fragment>', '#include <roughnessmap_fragment>\nroughnessFactor = mix(roughnessFactor, 0.04, gl);')
      .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance += vec3(1., .66, .36) * uGlow * gl * 1.6;');
  };
  m.customProgramCacheKey = () => key;
  return m;
}

// Lofted deckhouse: rounded-top sections along x. W = half-width, Yb/Yt = bottom/top heights.
function loft(THREE, x0, x1, n, W, Yb, Yt, r, seg = 6) {
  const pos = [], idx = []; let ring = 0;
  for (let i = 0; i <= n; i++) {
    const x = x0 + (x1 - x0) * i / n, w = Math.max(0.02, W(x)), yb = Yb(x), yt = Math.max(yb + 0.05, Yt(x)), rr = Math.min(r, w * 0.9, (yt - yb) * 0.9);
    const pts = [[w, yb], [w, yt - rr]];
    for (let k = 1; k <= seg; k++) { const a = k / seg * Math.PI / 2; pts.push([w - rr + rr * Math.cos(a), yt - rr + rr * Math.sin(a)]); }
    for (let k = 0; k <= seg; k++) { const a = Math.PI / 2 + k / seg * Math.PI / 2; pts.push([-w + rr + rr * Math.cos(a), yt - rr + rr * Math.sin(a)]); }
    pts.push([-w, yb]);
    ring = pts.length;
    pts.forEach(p => pos.push(x, p[1], p[0]));
  }
  for (let i = 0; i < n; i++) for (let j = 0; j < ring - 1; j++) { const a = i * ring + j, b = a + ring; idx.push(a, b, a + 1, b, b + 1, a + 1); }
  for (const [i, flip] of [[0, false], [n, true]]) {
    const c = pos.length / 3, base = i * ring; let cy = 0;
    for (let j = 0; j < ring; j++) { cy += pos[(base + j) * 3 + 1]; } cy /= ring;
    pos.push(pos[base * 3], cy, 0);
    for (let j = 0; j < ring - 1; j++) flip ? idx.push(c, base + j + 1, base + j) : idx.push(c, base + j, base + j + 1);
    flip ? idx.push(c, base, base + ring - 1) : idx.push(c, base + ring - 1, base);
  }
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); g.setIndex(idx); g.computeVertexNormals(); return g;
}
// plan shape helpers: elliptical nose forward of xn (reaching x1), rounded aft end behind xa (reaching x0)
const plan = (w, x0, xa, xn, x1) => x => {
  let f = 1;
  if (x > xn) f *= Math.sqrt(Math.max(0, 1 - Math.pow((x - xn) / (x1 - xn), 2)));
  if (x < xa) f *= Math.sqrt(Math.max(0, 1 - Math.pow((xa - x) / (xa - x0), 2)));
  return w * f;
};

function buildYacht(THREE, glowU) {
  const { X0, L } = HULL, sheerX = x => HULL.sheer(HULL.at(x)), beamX = x => HULL.beam(HULL.at(x));
  const yacht = new THREE.Group();
  const white = new THREE.MeshPhysicalMaterial({ color: 0xf2f2ef, roughness: 0.3, clearcoat: 1, clearcoatRoughness: 0.1 });
  const steel = new THREE.MeshStandardMaterial({ color: 0xe4e8ea, metalness: 1, roughness: 0.16 });
  const grey = new THREE.MeshStandardMaterial({ color: 0x8d9296, metalness: 0.3, roughness: 0.5 });
  const teakGLSL = `vec3 teak(vec3 p){ float plank = smoothstep(.0, .06, fract(p.z * 4.)); float grain = .92 + .08 * sin(p.x * 2.1 + floor(p.z * 4.) * 4.7); return mix(vec3(.4,.22,.09), vec3(.8,.52,.25) * grain, plank); }`;

  // ---------- hull ----------
  const NT = 200, NS = 48, pos = [], idx = [];
  for (const side of [1, -1]) {
    const base = pos.length / 3;
    for (let i = 0; i <= NT; i++) { const t = Math.pow(i / NT, 0.95); for (let j = 0; j <= NS; j++) { const p = HULL.section(t, j / NS); pos.push(X0 + L * t, p.y, side * p.w); } }
    for (let i = 0; i < NT; i++) for (let j = 0; j < NS; j++) { const a = base + i * (NS + 1) + j, b = a + NS + 1; side > 0 ? idx.push(a, b, a + 1, b, b + 1, a + 1) : idx.push(a, a + 1, b, b, a + 1, b + 1); }
  }
  const tc = pos.length / 3; pos.push(X0, (HULL.keel(0) + HULL.sheer(0)) / 2, 0);
  const ring = []; for (let j = 0; j <= NS; j++) ring.push(HULL.section(0, j / NS));
  const tr = [...ring.slice().reverse().map(p => [p.y, p.w]), ...ring.map(p => [p.y, -p.w])];
  tr.forEach(p => pos.push(X0, p[0], p[1])); for (let k = 0; k < tr.length - 1; k++) idx.push(tc, tc + 1 + k, tc + 2 + k); idx.push(tc, tc + tr.length, tc + 1);
  const hullGeo = new THREE.BufferGeometry(); hullGeo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); hullGeo.setIndex(idx); hullGeo.computeVertexNormals();
  const hullPaint = `vec3 paint(vec3 p, out float g){ g = 0.;
    vec3 c = vec3(.95,.95,.94);
    float side = step(.25, abs(p.z));
    // flared bow flank: the diagonal crease from the forefoot up to amidships, recessed below it
    float cy = .15 + (9.4 - p.x) * .112;
    float inBow = step(-2.2, p.x) * step(p.x, 9.6);
    c *= 1. - .1 * inBow * smoothstep(cy + .02, cy - .25, p.y) * side;
    c = mix(c, vec3(.55,.57,.6), inBow * side * (1. - smoothstep(.0, .025, abs(p.y - cy))) * .8);
    // rubbing strake aft
    c = mix(c, vec3(.62,.64,.66), side * step(p.x, -3.6) * (1. - smoothstep(.0, .02, abs(p.y - 1.58))) * .7);
    float w = 0.;
    // two rows of big oval windows amidships
    for (int i = 0; i < 4; i++) { float x = -3.1 + float(i) * 1.85;
      w = max(w, fill(rbox(vec2(p.x - x, p.y - 1.98), vec2(.4, .15), .14)));
      w = max(w, fill(rbox(vec2(p.x - x - .25, p.y - 1.42), vec2(.36, .13), .12))); }
    // paired round portholes
    for (int i = 0; i < 3; i++) { float x = -2.2 + float(i) * 1.85; w = max(w, fill(length(vec2(p.x - x, p.y - .86)) - .07)); w = max(w, fill(length(vec2(p.x - x - .22, p.y - .86)) - .07)); }
    for (int i = 0; i < 3; i++) { float x = -11.2 + float(i) * 1.25; w = max(w, fill(length(vec2(p.x - x, p.y - 1.95)) - .085)); w = max(w, fill(length(vec2(p.x - x - .26, p.y - 1.95)) - .085)); }
    // slit windows along the bow
    for (int i = 0; i < 6; i++) { float x = 5.2 + float(i) * .95; float y = 2.25 + .75 * pow((x + 12.) / 24., 2.2) - .42;
      w = max(w, fill(rbox(vec2(p.x - x, p.y - y), vec2(.26, .035), .03))); }
    w *= side;
    // engine-room air intake grille
    float gr = fill(rbox(vec2(p.x + 5.6, p.y - 2.0), vec2(1.05, .17), .03)) * side;
    c = mix(c, vec3(.5,.52,.55) * (.8 + .2 * step(.5, fract(p.x * 9.))), gr);
    c = mix(c, vec3(.03,.04,.05), w); g = w * .8;
    c = mix(vec3(.5,.52,.55), c, smoothstep(-.06, .02, p.y));
    return c; }`;
  const hullMat = paintMaterial(THREE, { side: THREE.DoubleSide }, hullPaint, 'hull', glowU);
  const hull = new THREE.Mesh(hullGeo, hullMat); yacht.add(hull);

  // ---------- main deck, bulwark ----------
  const dp = [], di = [], NW = 20;
  for (let i = 0; i <= NT; i++) { const t = i / NT, b = HULL.beam(t) * 0.97, h = HULL.sheer(t); for (let j = 0; j <= NW; j++) { const u = j / NW * 2 - 1; dp.push(X0 + L * t, h + 0.05 * (1 - u * u) * (b / 2.4), u * b); } }
  for (let i = 0; i < NT; i++) for (let j = 0; j < NW; j++) { const a = i * (NW + 1) + j, b = a + NW + 1; di.push(a, a + 1, b, b, a + 1, b + 1); }
  const deckGeo = new THREE.BufferGeometry(); deckGeo.setAttribute('position', new THREE.Float32BufferAttribute(dp, 3)); deckGeo.setIndex(di); deckGeo.computeVertexNormals();
  const deckMat = paintMaterial(THREE, { roughness: 0.62, clearcoat: 0.25 }, teakGLSL + `vec3 paint(vec3 p, out float g){ g = 0.; return teak(p); }`, 'deck', glowU);
  yacht.add(new THREE.Mesh(deckGeo, deckMat));
  // bulwark: a white ribbon standing on the sheer, higher at the bow
  const bp = [], bi = [], NB = 160;
  for (const s of [1, -1]) {
    const base = bp.length / 3;
    for (let i = 0; i <= NB; i++) { const t = 0.004 + 0.992 * i / NB, x = X0 + L * t, b = HULL.beam(t), h = HULL.sheer(t), hh = 0.22 + 0.2 * YS(0.6, 1, t);
      bp.push(x, h - 0.05, s * b, x, h + hh, s * b * 0.995, x, h + hh, s * (b - 0.09)); }
    for (let i = 0; i < NB; i++) for (let j = 0; j < 2; j++) { const a = base + i * 3 + j, b = a + 3; bi.push(a, a + 1, b, b, a + 1, b + 1); }
  }
  const bulGeo = new THREE.BufferGeometry(); bulGeo.setAttribute('position', new THREE.Float32BufferAttribute(bp, 3)); bulGeo.setIndex(bi); bulGeo.computeVertexNormals();
  const bulwark = new THREE.Mesh(bulGeo, new THREE.MeshPhysicalMaterial({ color: 0xf2f2ef, roughness: 0.3, clearcoat: 1, side: THREE.DoubleSide })); yacht.add(bulwark);

  // ---------- superstructure: three stacked decks ----------
  const T1 = { x0: -10.3, x1: 6.3, top: 3.45, W: plan(2.12, -10.3, -9.5, 2.0, 6.3) };
  const T2 = { x0: -9.3, x1: 2.1, top: 4.32, W: plan(1.68, -9.3, -8.6, -1.6, 2.1) };
  const T1W = x => Math.min(T1.W(x), beamX(x) - 0.22);
  const wallPaint = (band0, band1) => `vec3 paint(vec3 p, out float g){ g = 0.; vec3 c = vec3(.95,.95,.93);
    float band = smoothstep(${band0.toFixed(3)}, ${(band0 + 0.03).toFixed(3)}, p.y) * (1. - smoothstep(${(band1 - 0.03).toFixed(3)}, ${band1.toFixed(3)}, p.y));
    float mull = 1. - (1. - smoothstep(.0, .02, abs(fract(p.x / .9) - .5) - .47)) * .0;
    float m = smoothstep(.465, .48, abs(fract(p.x / .9) - .5));
    float gls = band * (1. - m * .85);
    c = mix(c, vec3(.03,.04,.05), gls); g = gls;
    return c; }`;
  // roofs are white with a white rim; teak only where people walk (inset deck panels)
  const roofPaint = (tx0, tx1, inset, top, Wjs) => teakGLSL + `vec3 paint(vec3 p, out float g){ g = 0.; vec3 c = vec3(.95,.95,.93);
    float w = ${Wjs};
    float tk = step(${(top - 0.012).toFixed(3)}, p.y) * step(${tx0.toFixed(2)}, p.x) * step(p.x, ${tx1.toFixed(2)}) * step(abs(p.z), w - ${inset.toFixed(2)});
    return mix(c, teak(p), tk); }`;
  // walls sit 0.14 inside the roof edge so every deck reads as a lid with a shadow line, like the reference
  const t1Geo = loft(THREE, T1.x0 + 0.1, T1.x1 - 0.14, 110, x => T1W(x) - 0.14, x => sheerX(x) - 0.1, () => T1.top - 0.15, 0.04);
  const t1 = new THREE.Mesh(t1Geo, paintMaterial(THREE, {}, wallPaint(Math.max(2.55, 0), 3.2), 'tier1', glowU)); yacht.add(t1);
  const r1Geo = loft(THREE, T1.x0, T1.x1, 110, T1W, () => T1.top - 0.2, () => T1.top, 0.1);
  yacht.add(new THREE.Mesh(r1Geo, paintMaterial(THREE, {}, roofPaint(-10.0, 4.3, 0.14, T1.top, '2.12'), 'roof1', glowU)));
  const t2Geo = loft(THREE, T2.x0 + 0.1, T2.x1 - 0.14, 90, x => T2.W(x) - 0.14, () => T1.top - 0.05, () => T2.top - 0.15, 0.04);
  const t2 = new THREE.Mesh(t2Geo, paintMaterial(THREE, {}, wallPaint(3.6, 4.12), 'tier2', glowU)); yacht.add(t2);
  const r2Geo = loft(THREE, T2.x0, T2.x1, 90, T2.W, () => T2.top - 0.2, () => T2.top, 0.1);
  yacht.add(new THREE.Mesh(r2Geo, paintMaterial(THREE, {}, roofPaint(-8.9, -4.6, 0.16, T2.top, '1.68'), 'roof2', glowU)));
  // waterplane floor so the mirror camera never sees into the open hull
  const fl = new THREE.Shape(); for (let i = 0; i <= 80; i++) { const x = X0 + 0.05 + (L * 0.9) * i / 80; fl[i ? 'lineTo' : 'moveTo'](x, -Math.max(0.01, HULL.section(HULL.at(x), 0.4).w - 0.02)); }
  for (let i = 80; i >= 0; i--) { const x = X0 + 0.05 + (L * 0.9) * i / 80; fl.lineTo(x, Math.max(0.01, HULL.section(HULL.at(x), 0.4).w - 0.02)); }
  const floor = new THREE.Mesh(new THREE.ShapeGeometry(fl).rotateX(Math.PI / 2), new THREE.MeshStandardMaterial({ color: 0x3a3f44, side: THREE.DoubleSide, roughness: 0.9 }));
  floor.position.y = 0.06; yacht.add(floor);
  // the eye: domed wheelhouse with a wraparound black windscreen
  const domeW = plan(1.55, -4.1, -4.05, -2.6, 0.1), domeTop = x => T2.top + 1.2 * (x > -2.6 ? Math.sqrt(Math.max(0, 1 - Math.pow((x + 2.6) / 2.95, 2))) : 1);
  const domeGeo = loft(THREE, -4.1, 0.1, 60, domeW, () => T2.top - 0.04, domeTop, 0.55, 10);
  const dome = new THREE.Mesh(domeGeo, paintMaterial(THREE, {}, `vec3 paint(vec3 p, out float g){ g = 0.;
    float eye = step(-2.9, p.x) * smoothstep(4.55, 4.58, p.y) * (1. - smoothstep(5.12, 5.15, p.y));
    eye = max(eye, step(-1.3, p.x) * smoothstep(4.55, 4.58, p.y) * step(p.y, 5.35) * step(abs(p.z), 1.05));
    g = eye * .6; return mix(vec3(.95,.95,.93), vec3(.02,.025,.03), eye); }`, 'dome', glowU)); yacht.add(dome);
  // aft terraces: stepped curved landings behind the decks
  const terr = loft(THREE, -11.85, -9.9, 24, plan(2.2, -11.85, -11.0, -9.95, -9.9), x => sheerX(x) - 0.05, () => sheerX(-11) + 0.12, 0.05);
  yacht.add(new THREE.Mesh(terr, paintMaterial(THREE, { roughness: 0.6, clearcoat: 0.2 }, teakGLSL + `vec3 paint(vec3 p, out float g){ g = 0.; return mix(vec3(.95,.95,.93), teak(p), step(${(sheerX(-11) + 0.1).toFixed(3)}, p.y)); }`, 'terr', glowU)));

  // ---------- rails and stanchions ----------
  const stanchions = [];
  const railMat = steel;
  function rail(fnW, xa, xb, y, inset, n = 80, step = 0.9) {
    const pts = [];
    for (let i = 0; i <= n; i++) { const x = xb - (xb - xa) * i / n; pts.push(new THREE.Vector3(x, y(x), Math.max(0, fnW(x) - inset))); }
    for (let i = 1; i <= n; i++) { const x = xa + (xb - xa) * i / n; pts.push(new THREE.Vector3(x, y(x), -Math.max(0, fnW(x) - inset))); }
    const curve = new THREE.CatmullRomCurve3(pts);
    yacht.add(new THREE.Mesh(new THREE.TubeGeometry(curve, n * 3, 0.028, 6), railMat));
    const len = curve.getLength(), k = Math.floor(len / step);
    for (let i = 0; i <= k; i++) { const p = curve.getPointAt(i / k); stanchions.push(p); }
  }
  const sheerRailY = x => sheerX(x) + 0.42 + 0.2 * YS(0.6, 1, HULL.at(x)) + 0.25;
  rail(x => beamX(x), X0 + 0.15, X0 + L - 0.35, sheerRailY, 0.06, 120, 1.1);
  rail(T1W, T1.x0 + 0.05, 4.4, () => T1.top + 0.62, 0.08, 70, 0.9);
  rail(T2.W, T2.x0 + 0.05, -1.0, () => T2.top + 0.62, 0.08, 60, 0.9);
  rail(plan(2.15, -11.8, -11.0, -9.95, -9.9), -11.8, -10.0, () => sheerX(-11) + 0.72, 0.05, 30, 0.8);
  const stG = new THREE.CylinderGeometry(0.018, 0.018, 0.62, 5);
  const st = new THREE.InstancedMesh(stG, railMat, stanchions.length); const mm = new THREE.Matrix4();
  stanchions.forEach((p, i) => { mm.makeTranslation(p.x, p.y - 0.31, p.z); st.setMatrixAt(i, mm); }); yacht.add(st);

  // ---------- radar arch, domes, mast, whips ----------
  const ax = -4.45;
  for (const z of [1.15, -1.15]) { const post = new THREE.Mesh(new THREE.BoxGeometry(0.42, 1.15, 0.14), white); post.position.set(ax, T2.top + 0.55, z); post.rotation.x = z > 0 ? -0.18 : 0.18; yacht.add(post); }
  const plate = new THREE.Mesh(new THREE.BoxGeometry(0.62, 0.1, 4.3), white); plate.position.set(ax, T2.top + 1.15, 0); yacht.add(plate);
  for (const [z, r] of [[1.5, 0.24], [-1.5, 0.24], [0.62, 0.16], [-0.62, 0.16]]) { const d = new THREE.Mesh(new THREE.SphereGeometry(r, 20, 12), white); d.position.set(ax, T2.top + 1.2 + r * 0.8, z); yacht.add(d); }
  const truss = new THREE.Mesh(new THREE.CylinderGeometry(0.05, 0.09, 1.7, 8), grey); truss.position.set(ax, T2.top + 2.0, 0); yacht.add(truss);
  const yard = new THREE.Mesh(new THREE.BoxGeometry(0.08, 0.08, 1.2), grey); yard.position.set(ax, T2.top + 2.35, 0); yacht.add(yard);
  const whip = (x, y0, z, h) => { const m = new THREE.Mesh(new THREE.CylinderGeometry(0.012, 0.02, h, 4), grey); m.position.set(x, y0 + h / 2, z); yacht.add(m); };
  whip(ax, T2.top + 2.8, 0, 1.7); whip(-1.25, T2.top, 0.75, 3.0); whip(-0.9, T2.top, -0.7, 2.6);
  // lattice foremast on the foredeck
  const fx = 7.05, fy = sheerX(fx);
  for (const [dx, dz] of [[0.16, 0.16], [-0.16, 0.16], [0.16, -0.16], [-0.16, -0.16]]) { const c = new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, 2.1, 5), steel); c.position.set(fx + dx, fy + 1.05, dz); yacht.add(c); }
  for (let i = 1; i <= 6; i++) { const rr = new THREE.Mesh(new THREE.TorusGeometry(0.23, 0.014, 4, 16), steel); rr.rotation.x = Math.PI / 2; rr.position.set(fx, fy + i * 0.32, 0); yacht.add(rr); }
  const fplat = new THREE.Mesh(new THREE.BoxGeometry(0.7, 0.06, 0.7), white); fplat.position.set(fx, fy + 2.12, 0); yacht.add(fplat);
  const fbase = new THREE.Mesh(new THREE.CylinderGeometry(0.34, 0.38, 0.18, 16), grey); fbase.position.set(fx, fy + 0.09, 0); yacht.add(fbase);
  whip(fx, fy + 2.12, 0, 1.5);

  // ---------- deck furniture ----------
  const poolWater = new THREE.MeshPhysicalMaterial({ color: 0x3a3d9c, roughness: 0.05, clearcoat: 1, transmission: 0, envMapIntensity: 1.3 });
  function spa(x, y, r) {
    const ring = new THREE.Mesh(new THREE.CylinderGeometry(r, r * 1.04, 0.3, 8), white); ring.position.set(x, y + 0.15, 0); ring.rotation.y = Math.PI / 8; yacht.add(ring);
    const lip = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.66, r * 0.66, 0.31, 8), grey); lip.position.set(x, y + 0.155, 0); lip.rotation.y = Math.PI / 8; yacht.add(lip);
    const wt = new THREE.Mesh(new THREE.CylinderGeometry(r * 0.56, r * 0.56, 0.32, 8), poolWater); wt.position.set(x, y + 0.16, 0); wt.rotation.y = Math.PI / 8; yacht.add(wt);
  }
  spa(8.75, sheerX(8.75), 0.82); spa(-6.35, T2.top, 1.05);
  const stripe = paintMaterial(THREE, { roughness: 0.85, clearcoat: 0 }, `vec3 paint(vec3 p, out float g){ g = 0.; return mix(vec3(.96), vec3(.36,.55,.86), step(.5, fract(p.z * 9.))); }`, 'stripe', glowU);
  const lounger = (x, y, z, ry) => { const m = new THREE.Mesh(new THREE.BoxGeometry(0.95, 0.07, 0.4), stripe); m.position.set(x, y + 0.2, z); m.rotation.set(0, ry, 0.18); yacht.add(m); };
  lounger(7.85, sheerX(7.85), 0.72, 0.35); lounger(7.85, sheerX(7.85), -0.72, -0.35);
  lounger(-7.9, T2.top, 1.25, 0); lounger(-7.9, T2.top, -1.25, 0);
  // tenders on the upper foredeck
  const tubeMat = new THREE.MeshStandardMaterial({ color: 0x6d7378, roughness: 0.7 });
  for (const z of [0.72, -0.72]) {
    const tg = new THREE.Group(); tg.position.set(3.15, T1.top + 0.22, z);
    const tube = new THREE.Mesh(new THREE.CapsuleGeometry(0.28, 1.35, 6, 14), white); tube.rotation.z = Math.PI / 2; tube.scale.set(0.75, 1, 1.25); tg.add(tube);
    const cons = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.22, 0.34), tubeMat); cons.position.y = 0.16; tg.add(cons);
    const mot = new THREE.Mesh(new THREE.SphereGeometry(0.1, 10, 8), new THREE.MeshStandardMaterial({ color: 0x8090c0 })); mot.position.set(0.85, 0.2, 0); tg.add(mot);
    yacht.add(tg);
  }
  // round tables aft and roof lights
  for (const [x, y] of [[-11.25, sheerX(-11) + 0.12], [-9.75, T1.top]]) for (const z of [0.85, -0.85]) {
    const tb = new THREE.Mesh(new THREE.CylinderGeometry(0.28, 0.28, 0.06, 18), white); tb.position.set(x, y + 0.42, z); yacht.add(tb);
    const ped = new THREE.Mesh(new THREE.CylinderGeometry(0.04, 0.06, 0.4, 6), grey); ped.position.set(x, y + 0.2, z); yacht.add(ped);
  }
  for (const [x, y, z] of [[5.0, T1.top, 0.75], [5.0, T1.top, -0.75], [0.9, T2.top, 0.85], [0.9, T2.top, -0.85], [-0.4, T2.top, 1.3], [-0.4, T2.top, -1.3], [-1.6, domeTop(-1.6) - 0.02, 0.5], [-1.6, domeTop(-1.6) - 0.02, -0.5]]) {
    const d = new THREE.Mesh(new THREE.SphereGeometry(0.07, 10, 6, 0, Math.PI * 2, 0, Math.PI / 2), grey); d.position.set(x, y, z); yacht.add(d);
  }
  // anchor pockets at the stem
  for (const z of [1, -1]) { const a = new THREE.Mesh(new THREE.BoxGeometry(0.45, 0.2, 0.06), grey); a.position.set(9.7, 2.35, z * (beamX(9.7) - 0.02)); a.rotation.z = -0.4; yacht.add(a); }

  // ---------- navigation lights (unlit, bright at night) ----------
  const navMat = c => new THREE.MeshBasicMaterial({ color: c, toneMapped: false, transparent: true, opacity: 0 });
  const nav = [
    [new THREE.SphereGeometry(0.08, 10, 8), 0xff3020, [4.9, 3.25, -(T1W(4.9) + 0.03)]],
    [new THREE.SphereGeometry(0.08, 10, 8), 0x20ff70, [4.9, 3.25, T1W(4.9) + 0.03]],
    [new THREE.SphereGeometry(0.08, 10, 8), 0xffffff, [ax, T2.top + 2.95, 0]],
    [new THREE.SphereGeometry(0.08, 10, 8), 0xffffff, [-12.05, 1.9, 0]]
  ].map(([g, c, p]) => { const m = new THREE.Mesh(g, navMat(c)); m.position.set(...p); yacht.add(m); return m; });
  const navGlow = [];
  const glowTex = (() => { const c = document.createElement('canvas'); c.width = c.height = 64; const x = c.getContext('2d'); const gr = x.createRadialGradient(32, 32, 0, 32, 32, 32); gr.addColorStop(0, 'rgba(255,255,255,1)'); gr.addColorStop(0.25, 'rgba(255,255,255,.35)'); gr.addColorStop(1, 'rgba(255,255,255,0)'); x.fillStyle = gr; x.fillRect(0, 0, 64, 64); return new THREE.CanvasTexture(c); })();
  nav.forEach(m => { const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: m.material.color, blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false, transparent: true, opacity: 0 })); s.scale.set(1.6, 1.6, 1); s.position.copy(m.position); yacht.add(s); navGlow.push(s); });
  const cabinLight = new THREE.PointLight(0xffb070, 0, 30, 1.6); cabinLight.position.set(-2, 3.6, 0); yacht.add(cabinLight);

  // ---------- engine room (for cutaway): twin mains, the starboard one carries the cooling story ----------
  const ex = -6.6, ez = 0.85;
  const iron = new THREE.MeshStandardMaterial({ color: 0x8a6a4e, metalness: 0.7, roughness: 0.4, transparent: true, opacity: 0 });
  const engine = new THREE.Group();
  const add = (g, x, y, z, rz = 0) => { const m = new THREE.Mesh(g, iron); m.position.set(x, y, z); m.rotation.z = rz; engine.add(m); return m; };
  for (const z of [ez, -ez]) {
    add(new THREE.BoxGeometry(3.0, 1.1, 1.15), ex, 0.45, z); add(new THREE.BoxGeometry(2.6, 0.4, 0.85), ex, 1.2, z);
    add(new THREE.CylinderGeometry(0.55, 0.55, 0.28, 28), ex - 1.7, 0.45, z, Math.PI / 2);
    add(new THREE.CylinderGeometry(0.2, 0.2, 1.8, 20), ex + 0.1, 1.6, z + Math.sign(z) * 0.4, Math.PI / 2);
  }
  add(new THREE.CylinderGeometry(0.22, 0.25, 0.45, 20), -2.2, -0.35, 0);
  engine.visible = false; engine.position.y = 0.5; yacht.add(engine);
  const coolantCurve = new THREE.CatmullRomCurve3([
    [ex + 2.5, -0.55, ez + 0.95], [ex + 2.2, 0.1, ez + 1.0], [ex + 1.8, 0.85, ez + 0.9], [ex + 1.2, 1.75, ez + 0.55], [ex - 0.9, 1.8, ez + 0.5], [ex - 1.6, 1.85, ez + 0.2], [ex - 2.3, 1.5, ez], [ex - 3.3, 1.15, ez * 0.6], [X0 + 0.25, 1.0, 0]
  ].map(p => new THREE.Vector3(...p)), false, 'catmullrom', 0.4);
  const flowU = { uT: { value: 0 }, uWarn: { value: 0 }, uO: { value: 0 } };
  const flowMat = new THREE.ShaderMaterial({ transparent: true, depthWrite: false, uniforms: flowU, toneMapped: false,
    vertexShader: `varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix*modelViewMatrix*vec4(position,1.); }`,
    fragmentShader: `uniform float uT, uWarn, uO; varying vec2 vUv; void main(){ float d = fract(vUv.x*40. - uT); float a = smoothstep(0.,.15,d)*smoothstep(.65,.4,d); vec3 c = mix(vec3(.75,.95,1.), vec3(1.,.5,.12), uWarn); gl_FragColor = vec4(c*(.5+a*1.2), uO*(.5+.5*a)); }` });
  const coolant = new THREE.Mesh(new THREE.TubeGeometry(coolantCurve, 200, 0.1, 10), flowMat); coolant.visible = false; coolant.position.y = 0.5; yacht.add(coolant);
  const sensors = [
    ['coolant', 'Coolant temperature', [ex + 0.6, 1.55, ez]], ['exhaust', 'Exhaust surface', [ex - 2.4, 1.5, ez]], ['flow', 'Raw-water flow', [ex + 2.2, 0.1, ez + 1.0]],
    ['rpm', 'Engine speed', [ex - 1.7, 0.45, ez]], ['bilge', 'Bilge pump current', [-2.2, -0.05, 0]], ['level', 'Bilge water level', [0.5, -0.55, 0.6]]
  ].map(([id, label, p]) => ({ id, label, p: new THREE.Vector3(p[0], p[1] + 0.5, p[2]) }));

  // x-ray shell
  const xrayU = { uO: { value: 0 } };
  const xrayMat = new THREE.ShaderMaterial({ transparent: true, depthWrite: false, side: THREE.DoubleSide, uniforms: xrayU, toneMapped: false,
    vertexShader: `varying vec3 vN; varying vec3 vV; varying float vY; void main(){ vec4 w = modelMatrix*vec4(position,1.); vY = w.y; vN = normalize(mat3(modelMatrix)*normal); vV = normalize(cameraPosition - w.xyz); gl_Position = projectionMatrix*viewMatrix*w; }`,
    fragmentShader: `uniform float uO; varying vec3 vN; varying vec3 vV; varying float vY; void main(){ float f = pow(1.-abs(dot(vN,vV)), 2.); gl_FragColor = vec4(mix(vec3(.85,.93,1.), vec3(1.), f), uO*(f*.75+.08)); }` });
  const xray = new THREE.Group(); [hullGeo, t1Geo, t2Geo, r1Geo, r2Geo, domeGeo].forEach(g => xray.add(new THREE.Mesh(g, xrayMat))); xray.visible = false; yacht.add(xray);
  const solids = []; yacht.traverse(o => { if (o.isMesh && o.material && o.material.isMeshStandardMaterial && o.parent !== engine) solids.push(o.material); });

  return { yacht, hull, nav, navGlow, cabinLight, engine, iron, coolant, flowU, sensors, xray, xrayU, solids: [...new Set(solids)] };
}

function makeWaterNormals(THREE, size = 512) {
  const c = document.createElement('canvas'); c.width = c.height = size; const ctx = c.getContext('2d'); const img = ctx.createImageData(size, size);
  const waves = []; let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  for (let i = 0; i < 48; i++) { const R = 16 + Math.pow(i / 47, 1.2) * 80, a = rnd() * 6.283; const kx = Math.round(Math.cos(a) * R), ky = Math.round(Math.sin(a) * R * 0.75); if (!kx && !ky) continue; const k = Math.hypot(kx, ky); waves.push([kx, ky, 1 / Math.pow(k, 1.7), rnd() * 6.283]); }
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    const u = x / size, v = y / size; let dx = 0, dy = 0;
    for (const [kx, ky, a, ph] of waves) { const s = Math.cos(6.2832 * (kx * u + ky * v) + ph) * a * 6.2832; dx += s * kx; dy += s * ky; }
    let nx = -dx * 0.11, ny = -dy * 0.11, nz = 1; const l = Math.hypot(nx, ny, nz); nx /= l; ny /= l; nz /= l;
    const o = (y * size + x) * 4; img.data[o] = (nx * 0.5 + 0.5) * 255; img.data[o + 1] = (ny * 0.5 + 0.5) * 255; img.data[o + 2] = (nz * 0.5 + 0.5) * 255; img.data[o + 3] = 255;
  }
  ctx.putImageData(img, 0, 0); const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; return t;
}

const NOISE = `float h21(vec2 p){ return fract(sin(dot(p, vec2(127.1,311.7)))*43758.5453); }
float vn(vec2 p){ vec2 i = floor(p), f = fract(p); f = f*f*(3.-2.*f); return mix(mix(h21(i),h21(i+vec2(1,0)),f.x), mix(h21(i+vec2(0,1)),h21(i+vec2(1,1)),f.x), f.y); }
float fbm(vec2 p){ float s = 0., a = .5; for(int i=0;i<5;i++){ s += a*vn(p); p = p*2.03 + 17.1; a *= .5; } return s; }`;


// ===== Ocean 2: Gerstner swell, sky cube reflections, crest foam, sun glitter, horizon haze, underwater grade =====
// Same world API as makeOceanWorld: { scene, camera, S, update, Y, rig }. The yacht rides the waves it sits in.
const WAVES = [ // wavelength (m), direction offset (rad), steepness
  [46, 0.0, 0.11], [29, 0.45, 0.095], [18, -0.38, 0.085], [11.5, 0.85, 0.07], [7.4, -0.75, 0.06], [4.7, 0.3, 0.05], [3.0, 1.25, 0.04], [1.9, -1.05, 0.03]
];
const WIND = Math.PI + 0.35; // swell runs from the starboard bow toward the stern
const GERSTNER_GLSL = (() => {
  const rows = WAVES.map(([L, d, s]) => { const k = 2 * Math.PI / L, c = Math.sqrt(9.8 / k), a = WIND + d; return `vec4(${Math.cos(a).toFixed(5)}, ${Math.sin(a).toFixed(5)}, ${k.toFixed(5)}, ${c.toFixed(5)})`; });
  const st = WAVES.map(w => w[2].toFixed(4));
  return `const int NW = ${WAVES.length};
  const vec4 WV[NW] = vec4[NW](${rows.join(', ')});
  const float WS[NW] = float[NW](${st.join(', ')});
  // returns displacement; writes normal and crest measure. amp scales the whole sea, fadeDist fades short waves with distance
  vec3 gerstner(vec2 p, float t, float amp, float dist, out vec3 n, out float crest) {
    vec3 d = vec3(0.); vec3 nn = vec3(0., 1., 0.); crest = 0.;
    for (int i = 0; i < NW; i++) {
      vec4 w = WV[i]; float L = 6.2832 / w.z;
      float fade = clamp(1. - dist / (L * 55.), 0., 1.);
      float s = WS[i] * amp * fade; float a = s / w.z;
      float f = w.z * (dot(w.xy, p) - w.w * t);
      float S = sin(f), C = cos(f);
      d.xz += w.xy * (a * C * .85); d.y += a * S;
      nn.x -= w.x * s * C; nn.z -= w.y * s * C; nn.y -= .85 * s * S;
      crest += s * S;
    }
    n = normalize(nn); return d;
  }`;
})();
function waveHeight(x, z, t, amp) { // CPU twin of the vertex shader (height only)
  let y = 0;
  for (const [L, d, s] of WAVES) { const k = 2 * Math.PI / L, c = Math.sqrt(9.8 / k), a = WIND + d; y += (s * amp / k) * Math.sin(k * (Math.cos(a) * x + Math.sin(a) * z - c * t)); }
  return y;
}

function gerstnerCPU(x, z, t, amp) {
  let dx = 0, dz = 0, y = 0;
  for (const [L, d, s] of WAVES) { const k = 2 * Math.PI / L, c = Math.sqrt(9.8 / k), a = WIND + d, ux = Math.cos(a), uz = Math.sin(a); const A = s * amp / k, f = k * (ux * x + uz * z - c * t), C = Math.cos(f);
    dx += ux * A * C * 0.85; dz += uz * A * C * 0.85; y += A * Math.sin(f); }
  return [dx, y, dz];
}
function surfaceY(x, z, t, amp, drift) {
  const calmR = Math.hypot(x / 13.5, z / 3.2) * 6 - 6, s = Math.min(1, Math.max(0, calmR / 7)), calm = 0.45 + 0.55 * s * s * (3 - 2 * s);
  const X = x + drift, d0 = gerstnerCPU(X, z, t, amp * calm), d1 = gerstnerCPU(X - d0[0], z - d0[2], t, amp * calm);
  return d1[1];
}
function makeOceanWorld2(THREE, renderer, opt = {}) {
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(opt.fov || 36, 1, 0.3, 30000);
  renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.5;
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFShadowMap;
  const sun = new THREE.Vector3();
  const sky = new Sky(); sky.scale.setScalar(20000); scene.add(sky);
  const su = sky.material.uniforms; su.turbidity.value = 5.5; su.rayleigh.value = 1.5; su.mieCoefficient.value = 0.004; su.mieDirectionalG.value = 0.88;
  // the sky is rendered into a cube once per sun move: it lights the yacht (PMREM) and the sea reflects it
  const envScene = new THREE.Scene(); const sky2 = new Sky(); sky2.scale.setScalar(1000); envScene.add(sky2);
  const cubeRT = new THREE.WebGLCubeRenderTarget(256, { type: THREE.HalfFloatType, generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter });
  const cubeCam = new THREE.CubeCamera(1, 5000, cubeRT); envScene.add(cubeCam);
  const pmrem = new THREE.PMREMGenerator(renderer); let envRT = null, lastEnv = 999;

  const sunLight = new THREE.DirectionalLight(0xfff1df, 2.4); sunLight.castShadow = true;
  sunLight.shadow.mapSize.set(2048, 2048); const sc = sunLight.shadow.camera; sc.left = -17; sc.right = 17; sc.top = 17; sc.bottom = -17; sc.near = 1; sc.far = 240;
  sunLight.shadow.bias = -0.0004; sunLight.shadow.normalBias = 0.03; sunLight.shadow.radius = 3;
  scene.add(sunLight); scene.add(sunLight.target);
  const hemi = new THREE.HemisphereLight(0xcfe3ff, 0x0d2230, 0.45); scene.add(hemi);

  const glowU = { value: 0 };
  const Y = buildYacht(THREE, glowU);
  const rig = new THREE.Group(); scene.add(rig); rig.add(Y.yacht);
  const noShadow = new Set([Y.xray, Y.engine, Y.coolant, ...Y.nav, ...Y.navGlow]);
  Y.yacht.traverse(o => { if (!o.isMesh) return; let p = o, skip = false; while (p) { if (noShadow.has(p)) skip = true; p = p.parent; } if (!skip) { o.castShadow = true; o.receiveShadow = true; } });

  // ---- the sea: a radial grid that follows the camera, displaced by Gerstner waves ----
  const rings = [0]; let r = 0.35; while (r < 2600) { rings.push(r); r *= 1.042; } rings.push(6000, 14000);
  const SEG = 360, pos = [], idx = [];
  pos.push(0, 0, 0);
  for (let j = 1; j < rings.length; j++) for (let i = 0; i < SEG; i++) { const a = i / SEG * Math.PI * 2; pos.push(Math.cos(a) * rings[j], 0, Math.sin(a) * rings[j]); }
  for (let i = 0; i < SEG; i++) idx.push(0, 1 + (i + 1) % SEG, 1 + i);
  for (let j = 1; j < rings.length - 1; j++) for (let i = 0; i < SEG; i++) { const a = 1 + (j - 1) * SEG + i, b = 1 + (j - 1) * SEG + (i + 1) % SEG, c = a + SEG, d = b + SEG; idx.push(a, b, c, b, d, c); }
  const seaGeo = new THREE.BufferGeometry(); seaGeo.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3)); seaGeo.setIndex(idx);
  const normalsTex = makeWaterNormals(THREE, 512);
  const seaU = {
    uT: { value: 0 }, uDrift: { value: 0 }, uAmp: { value: opt.amp ?? 0.5 }, uCenter: { value: new THREE.Vector2() },
    uSky: { value: cubeRT.texture }, uNormals: { value: normalsTex }, uSun: { value: new THREE.Vector3(0, 1, 0) }, uSunCol: { value: new THREE.Color(1, .9, .75) },
    uDeep: { value: new THREE.Color(0.006, 0.042, 0.068) }, uScatter: { value: new THREE.Color(0.03, 0.2, 0.18) }, uNight: { value: 0 },
    uSpeed: { value: 1 }, uHalo: { value: 0 }, uHaloCol: { value: new THREE.Color(1, .62, .18) }, uRings: { value: 0 }, uRingCol: { value: new THREE.Color(.49, .88, .69) }, uSweep: { value: 0 }, uWarn: { value: 0 },
    uHaze: { value: new THREE.Color(0.6, 0.65, 0.7) }, uGold: { value: 0 }
  };
  const seaMat = new THREE.ShaderMaterial({ uniforms: seaU, side: THREE.DoubleSide,
    vertexShader: `uniform float uT, uDrift, uAmp; uniform vec2 uCenter; varying vec3 vW; varying float vDist;
      ${GERSTNER_GLSL}
      void main(){
        vec3 p = position; p.xz += uCenter;
        float dist = length(p.xz - cameraPosition.xz);
        // the hull calms the water right beside it
        float calm = mix(.45, 1., smoothstep(0., 7., length(vec2(p.x / 13.5, p.z / 3.2)) * 6. - 6.));
        vec3 n; float cr;
        vec3 d = gerstner(p.xz + vec2(uDrift, 0.), uT, uAmp * calm * (1. - smoothstep(900., 2600., dist)), dist, n, cr);
        p += d; vW = p; vDist = dist;
        gl_Position = projectionMatrix * viewMatrix * vec4(p, 1.);
      }`,
    fragmentShader: `uniform float uT, uDrift, uAmp, uNight, uSpeed, uHalo, uRings, uSweep, uWarn, uGold; uniform samplerCube uSky; uniform sampler2D uNormals;
      uniform vec3 uSun, uSunCol, uDeep, uScatter, uHaloCol, uRingCol, uHaze; varying vec3 vW; varying float vDist;
      ${GERSTNER_GLSL}
      ${NOISE}
      vec3 skyCol(vec3 r){ r.y = max(r.y, .015); return textureLod(uSky, r, 0.).rgb; }
      void main(){
        float dist = length(vW.xz - cameraPosition.xz);
        vec3 n; float crest;
        float calm = mix(.45, 1., smoothstep(0., 7., length(vec2(vW.x / 13.5, vW.z / 3.2)) * 6. - 6.));
        gerstner(vW.xz + vec2(uDrift, 0.), uT, uAmp * calm * (1. - smoothstep(900., 2600., dist)), dist, n, crest);
        vec2 q = vW.xz + vec2(uDrift, 0.);
        // capillary ripples: two scrolling normal maps, softer with distance so far water does not shimmer
        vec3 r1 = texture2D(uNormals, q / 14. + vec2(uT * .016, uT * .011)).rbg * 2. - 1.;
        vec3 r2 = texture2D(uNormals, q / 5.1 - vec2(uT * .027, -uT * .015)).rbg * 2. - 1.;
        float rf = .32 * (1. - smoothstep(15., 260., dist));
        vec3 nd = normalize(n + vec3(r1.x + r2.x * .55, 0., r1.z + r2.z * .55) * rf);
        vec3 V = normalize(cameraPosition - vW);
        bool under = !gl_FrontFacing; if (under) nd = -nd;
        float NV = max(dot(nd, V), 0.);
        float F = .02 + .98 * pow(1. - NV, 5.);
        vec3 R = reflect(-V, nd);
        vec3 refl = skyCol(R);
        vec3 L = normalize(uSun);
        float day = smoothstep(-.05, .25, L.y);
        // body: deep blue, plus green light scattered through the thin backs of the waves
        float back = pow(max(dot(V, normalize(-L + vec3(0., .35, 0.))), 0.), 3.);
        float sss = back * clamp(crest * 2.2 / max(uAmp, .2) + .25, 0., 1.) * .8 + .22 * clamp(crest / max(uAmp, .2) + .4, 0., 1.);
        vec3 body = uDeep * (.35 + .9 * day) + uScatter * sss * (1. - uNight) * (.25 + .75 * day);
        vec3 col = mix(body, refl, F);
        float RL = max(dot(R, L), 0.);
        col += uSunCol * (pow(RL, 1400.) * 90. + pow(RL, 160.) * 3. + pow(RL, 18.) * .06) * (1. - uNight) * smoothstep(-.02, .04, L.y);
        // golden water: a warm sparkle field lit from just behind the lens, the look of a low sun seen from a drone
        vec3 Lg = normalize(vec3(L.x, 1.4, L.z));
        float g = max(dot(R, Lg), 0.);
        vec3 goldC = vec3(1., .6, .2);
        vec3 gold = vec3(.035, .018, .006) + goldC * (pow(g, 14.) * .55 + pow(g, 90.) * 3.5 + pow(g, 600.) * 18.) + refl * F * vec3(1.2, .8, .45);
        col = mix(col, gold, uGold);
        // foam: whitecaps on the crests
        float fn = fbm(q * .45 + uT * .12), fn2 = fbm(q * 1.6 - uT * .25);
        float cap = smoothstep(.62, .9, crest / max(uAmp, .2) * .8 + fn * .35) * smoothstep(.5, .72, fn2) * .7;
        // the yacht's wake and hull wash, in yacht coordinates (bow toward +x, the hull spans x -12..9.6)
        vec2 lp = vW.xz;
        float t = (lp.x + 12.) / 24.;
        float bm = t < .45 ? 2.42 : 2.42 * pow(max(0., 1. - pow((t - .45) / .55, 2.)), .8);
        float bw = bm * (t < .6 ? .92 : .62);
        float e = abs(lp.y) - bw;
        float inHull = step(-12.3, lp.x) * step(lp.x, 9.6);
        float hullBand = exp(-pow(max(e, 0.) / (.3 + .8 * smoothstep(.55, 1., t)), 2.)) * step(-.15, e) * inHull * (smoothstep(.55, 1., t) * 1.2 + .5);
        float dd = -12. - lp.x; float z = abs(lp.y);
        float spread = 2.3 + dd * .354;
        float arm = exp(-pow((z - spread) / (.45 + dd * .035), 2.)) * (1. - smoothstep(10., 160., dd)) * smoothstep(-1., 3., dd);
        float cw = 2.2 + dd * .08;
        float cen = exp(-pow(lp.y / cw, 2.)) * (1. - smoothstep(0., 110., dd)) * smoothstep(-1., .5, dd);
        float sp = uT * uSpeed * 6.;
        float wn = fbm(vec2(lp.x * .3 + sp, lp.y * .5)), wn2 = fbm(vec2(lp.x * 1.1 + sp * 1.3, lp.y * 1.6)), wn3 = fbm(vec2(lp.x * 2.6 + sp * 1.6, lp.y * 3.1));
        float aer = cen * (1. - smoothstep(5., 90., dd)) * uSpeed; // aerated water: turquoise under the foam
        float wake = arm * smoothstep(.45, .72, wn * .7 + wn3 * .45) + cen * smoothstep(.42 + dd * .004, .7, wn2 * .65 + wn * .45) * (1. - smoothstep(0., 70., dd) * .6);
        wake *= uSpeed;
        float hf = hullBand * smoothstep(.38, .68, fbm(vec2(lp.x * 1.2 + sp, lp.y * 1.8 + uT))) * (.3 + .7 * uSpeed);
        // the water darkens right against the hull, where the sky is hidden
        float ao = exp(-pow(max(e, 0.) / 1.2, 2.)) * inHull * .45;
        col *= 1. - ao * (1. - uGold * .5);
        vec3 lightAmt = vec3(.35 + .65 * day) * (1. - uNight * .85);
        col = mix(col, vec3(.07, .32, .33) * lightAmt + refl * F * .4, clamp(aer * .55, 0., 1.) * (1. - uGold * .4));
        float foam = clamp(cap + wake * .95 + hf * .9, 0., 1.);
        vec3 foamCol = (vec3(.86, .9, .92) * (.3 + .7 * day) + skyCol(vec3(0., 1., 0.)) * .35) * (1. - uNight * .85);
        foamCol = mix(foamCol, vec3(1., .78, .5) * (.5 + .5 * day), uGold * .55);
        col = mix(col, foamCol, foam * (1. - smoothstep(200., 900., dist)));
        // plotter rings, sweep and the watch halo are painted onto the water so they ride the swell
        float rr = length(lp);
        float ring = 0.; for (int i = 1; i <= 3; i++) ring += exp(-pow((rr - float(i) * 13. - 5.) / .12, 2.));
        float tick = step(41.5, rr) * step(rr, 43.5) * step(.92, fract(atan(lp.y, lp.x) / 6.2832 * 72.));
        float cross = (exp(-pow(lp.y / .08, 2.)) + exp(-pow(lp.x / .08, 2.))) * step(rr, 42.);
        float ang = mod(atan(lp.y, lp.x) - uSweep, 6.2832);
        float sweep = smoothstep(.6, 0., ang) * step(rr, 42.) * .35;
        col += uRingCol * (ring * .9 + tick * .8 + cross * .35 + sweep) * uRings;
        vec2 hq = lp * vec2(.62, 1.); float hr = length(hq);
        float halo = exp(-pow((hr - 14.5) / .5, 2.)) + exp(-pow((hr - 14.5) / 3., 2.)) * .25 + exp(-pow((hr - mod(uT * 9., 40.)) / 1.2, 2.)) * .5 * (1. - smoothstep(10., 40., hr));
        col += uHaloCol * halo * uHalo * 2.;
        // haze toward the horizon blends the sea into the sky
        vec3 hz = skyCol(normalize(vec3(-V.x, .02, -V.z)));
        col = mix(col, hz, smoothstep(250., 4200., dist) * .92);
        if (under) { float cw = dot(-V, vec3(0., 1., 0.)) + (nd.x + nd.z) * .1; float win = smoothstep(.6, .72, cw); col = mix(uDeep * 2.2 + uScatter * .22 * (.4 + day), skyCol(normalize(vec3(-V.x, -V.y * 1.4, -V.z) + nd * .3)) * .5 + uScatter * .3, win); col *= .7 + .6 * clamp(r1.x * .6 + r2.z * .4 + .5, 0., 1.) * (1. - smoothstep(10., 120., dist)); }
        gl_FragColor = vec4(col, 1.);
        #include <tonemapping_fragment>
        #include <colorspace_fragment>
      }` });
  const sea = new THREE.Mesh(seaGeo, seaMat); sea.frustumCulled = false; scene.add(sea);

  // night: stars
  const sp = new Float32Array(2400 * 3); for (let i = 0; i < 2400; i++) { const a = Math.random() * Math.PI * 2, e = Math.asin(Math.random() * 0.98 + 0.02); sp.set([Math.cos(a) * Math.cos(e) * 9000, Math.sin(e) * 9000, Math.sin(a) * Math.cos(e) * 9000], i * 3); }
  const sg = new THREE.BufferGeometry(); sg.setAttribute('position', new THREE.BufferAttribute(sp, 3));
  const stars = new THREE.Points(sg, new THREE.PointsMaterial({ color: 0xffffff, size: 1.6, sizeAttenuation: false, transparent: true, opacity: 0, toneMapped: false, depthWrite: false })); scene.add(stars);

  // ---- underwater: fog, caustics and light shafts, applied per pixel below the waterline (so a split-level shot works) ----
  const rt = new THREE.WebGLRenderTarget(4, 4, { type: THREE.HalfFloatType, depthTexture: new THREE.DepthTexture(4, 4) });
  const postU = { tColor: { value: rt.texture }, tDepth: { value: rt.depthTexture }, uInvProj: { value: new THREE.Matrix4() }, uCamW: { value: new THREE.Matrix4() }, uNear: { value: 0.3 }, uFar: { value: 30000 },
    uLevel: { value: 0 }, uT: { value: 0 }, uExposure: { value: 0.5 }, uDeep: seaU.uDeep, uScatter: seaU.uScatter, uSunY: { value: 1 }, uWarn: { value: 0 }, uDrops: { value: 0 }, uAspect: { value: 1 }, uAmp: seaU.uAmp, uDrift: seaU.uDrift };
  const post = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({ uniforms: postU, depthTest: false, depthWrite: false,
    vertexShader: `varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0., 1.); }`,
    fragmentShader: `uniform sampler2D tColor, tDepth; uniform mat4 uInvProj, uCamW; uniform float uNear, uFar, uLevel, uT, uExposure, uSunY, uWarn, uDrops, uAspect, uAmp, uDrift;
      ${GERSTNER_GLSL} uniform vec3 uDeep, uScatter; varying vec2 vUv;
      ${NOISE}
      vec3 rrtFit2(vec3 v){ vec3 a = v * (v + .0245786) - .000090537; vec3 b = v * (.983729 * v + .4329510) + .238081; return a / b; }
      vec3 aces2(vec3 c){ const mat3 I = mat3(vec3(.59719,.07600,.02840), vec3(.35458,.90834,.13383), vec3(.04823,.01566,.83777)); const mat3 O = mat3(vec3(1.60475,-.10208,-.00327), vec3(-.53108,1.10813,-.07276), vec3(-.07367,-.00605,1.07602)); c *= uExposure / .6; c = I * c; c = rrtFit2(c); c = O * c; return clamp(c, 0., 1.); }
      vec3 srgb2(vec3 c){ return mix(c * 12.92, 1.055 * pow(c, vec3(1. / 2.4)) - .055, step(.0031308, c)); }
      vec2 drops(vec2 uv, out float rim){
        // water drops left on the lens after it breaks the surface: each one flips and magnifies what is behind it
        vec2 off = vec2(0.); rim = 0.;
        for (int k = 0; k < 2; k++) {
          float sc = k == 0 ? 5. : 11.;
          vec2 g = uv * vec2(sc * uAspect, sc); vec2 id = floor(g); vec2 f = fract(g) - .5;
          float h = h21(id + float(k) * 7.31);
          if (h > uDrops * (k == 0 ? .22 : .3)) continue;
          vec2 c = (vec2(h21(id + 3.1), h21(id + 9.7)) - .5) * .45;
          float r = (k == 0 ? .2 : .16) + .2 * h21(id + 5.5);
          vec2 d = (f - c) * vec2(1., 1.18); float l = length(d) / r;
          float m = 1. - smoothstep(.85, 1., l);
          off += d * m * 2.4 / sc; rim += m * smoothstep(.55, 1., l) - m * smoothstep(.25, 0., length(d / r - vec2(-.35, .4))) * 1.6;
        }
        return off;
      }
      void main(){
        float rim; vec2 dOff = uDrops > 0. ? drops(vUv, rim) : vec2(0.);
        if (uDrops <= 0.) rim = 0.;
        vec2 uv = vUv - dOff;
        vec3 c = texture2D(tColor, uv).rgb;
        vec4 ndc = vec4(vUv * 2. - 1., -1., 1.); vec4 vp = uInvProj * ndc; vp /= vp.w;
        vec3 ro = (uCamW * vec4(0., 0., 0., 1.)).xyz; vec3 rd = normalize((uCamW * vec4(vp.xyz, 0.)).xyz);
        // the lens sits at the waterline: a pixel is underwater when its ray, just in front of the lens, is below the surface
        // sample the same Gerstner surface the sea is drawn with, just past the near plane
        vec3 fwd = (uCamW * vec4(0., 0., -1., 0.)).xyz; vec3 lp = ro + rd * (uNear * 1.02 / max(dot(rd, fwd), .2)); vec3 gn; float gc;
        float calm = mix(.45, 1., smoothstep(0., 7., length(vec2(lp.x / 13.5, lp.z / 3.2)) * 6. - 6.));
        vec2 x0 = lp.xz + vec2(uDrift, 0.);
        vec3 d0 = gerstner(x0, uT, uAmp * calm, 0., gn, gc);
        vec3 d1 = gerstner(x0 - d0.xz, uT, uAmp * calm, 0., gn, gc);
        float h = lp.y - d1.y;
        float under = 1. - smoothstep(-.004, .004, h);
        if (under > 0.) {
          float zd = texture2D(tDepth, uv).x; float zn = zd * 2. - 1.;
          float lin = 2. * uNear * uFar / (uFar + uNear - zn * (uFar - uNear));
          float dist = lin / max(dot(rd, (uCamW * vec4(0., 0., -1., 0.)).xyz), .05);
          vec3 wp = ro + rd * dist;
          vec3 absorb = exp(-dist * vec3(.16, .045, .035));
          float lightDown = exp(min(ro.y, 0.) * .08);
          vec3 fogc = (uDeep * 3. + uScatter * .5 * max(uSunY, .08)) * (.14 + 1.15 * smoothstep(-.7, .6, rd.y)) * lightDown;
          vec3 uc = mix(c * absorb, fogc, 1. - exp(-dist * .045));
          // caustics on anything close under the surface
          vec2 cq = wp.xz * .5; float cs = pow(abs(sin(fbm(cq + uT * .35) * 9.) * sin(fbm(cq * 1.3 - uT * .27) * 7.)), 5.);
          uc += vec3(.5, .85, .8) * cs * exp(-max(-wp.y, 0.) * .2) * smoothstep(.45, .9, -wp.y) * (1. - smoothstep(20., 70., dist)) * 1.4 * max(uSunY, 0.);
          // light shafts falling through the surface
          vec2 sd = rd.xz / max(rd.y + 1.1, .15);
          float sh = pow(fbm(vec2(sd.x * 5. + uT * .04, sd.y * 5.)), 3.) * smoothstep(-.2, .8, rd.y);
          uc += vec3(.3, .65, .62) * sh * .6 * max(uSunY, .1) * lightDown;
          // drifting specks catch the light
          vec2 sg = rd.xy / (abs(rd.z) + .3) * 260. + vec2(0., uT * 6.); float sk = step(.9965, h21(floor(sg))) * (1. - smoothstep(.15, .5, length(fract(sg) - .5)));
          uc += vec3(.5, .75, .72) * sk * .12 * lightDown;
          uc = mix(uc, uc * vec3(1.5, .75, .35), uWarn * .3);
          c = mix(c, uc, under);
        }
        // meniscus: a thin bright line where the lens cuts the surface
        c += vec3(.75, .88, 1.) * exp(-pow(h / .0025, 2.)) * .25;
        c *= 1. - clamp(rim, 0., 1.) * .45 * uDrops; c += max(-rim, 0.) * .25 * uDrops;
        vec3 o = srgb2(aces2(c));
        o += (h21(vUv * 1000. + fract(uT)) - .5) * .02;
        gl_FragColor = vec4(o, 1.);
      }` }));
  const postScene = new THREE.Scene(); postScene.add(post); const postCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);

  const S = { sunElev: 4, sunAzim: 200, exposure: 0.5, night: 0, speed: 1, xray: 0, warn: 0, halo: 0, glow: 0, rings: 0, gold: 0, amp: opt.amp ?? 0.5, under: 0, drops: 0, ride: 0, rideOff: 0 };
  function setSun() {
    const phi = THREE.MathUtils.degToRad(90 - S.sunElev), th = THREE.MathUtils.degToRad(S.sunAzim);
    sun.setFromSphericalCoords(1, phi, th);
    su.sunPosition.value.copy(sun); seaU.uSun.value.copy(sun);
    if (Math.abs(S.sunElev - lastEnv) > 2.5 || Math.abs((S.sunAzim - (setSun.az ?? 999))) > 8) {
      lastEnv = S.sunElev; setSun.az = S.sunAzim; sky2.material.uniforms.sunPosition.value.copy(sun);
      for (const k of ['turbidity', 'rayleigh', 'mieCoefficient', 'mieDirectionalG']) sky2.material.uniforms[k].value = su[k].value;
      const tm = renderer.toneMapping; renderer.toneMapping = THREE.NoToneMapping; cubeCam.update(renderer, envScene); renderer.toneMapping = tm;
      if (envRT) envRT.dispose(); envRT = pmrem.fromScene(envScene); scene.environment = envRT.texture;
    }
  }
  let t = 0, drift = 0; const boat = { h: 0, p: 0, r: 0 }; const size = new THREE.Vector2();
  function update(dt) {
    t += dt; drift += dt * S.speed * 6;
    // a lens housing that floats: ride the surface exactly (used for split level shots)
    if (S.ride > 0.001) { const sy = surfaceY(camera.position.x, camera.position.z, t, S.amp, drift); camera.position.y += (sy + S.rideOff - camera.position.y) * Math.min(1, S.ride); camera.updateMatrixWorld(); }
    setSun();
    const day = THREE.MathUtils.clamp((S.sunElev + 2) / 10, 0, 1);
    sunLight.intensity = 2.8 * day * (1 - S.night); sunLight.color.setRGB(1, 0.72 + 0.26 * day, 0.5 + 0.45 * day);
    sunLight.position.copy(sun).multiplyScalar(90); sunLight.target.position.set(0, 0, 0);
    hemi.intensity = 0.5 * (1 - S.night * 0.88);
    renderer.toneMappingExposure = S.exposure;
    seaU.uT.value = t; seaU.uDrift.value = drift; seaU.uAmp.value = S.amp; seaU.uNight.value = S.night; seaU.uSpeed.value = S.speed;
    seaU.uSunCol.value.setRGB(1, 0.78 + 0.2 * day, 0.55 + 0.4 * day).multiplyScalar(1 + S.gold * 0.6);
    seaU.uHalo.value = S.halo; if (S.haloRGB) seaU.uHaloCol.value.setRGB(S.haloRGB[0], S.haloRGB[1], S.haloRGB[2]); else seaU.uHaloCol.value.setRGB(1, 0.62 + 0.38 * (1 - S.warn), 0.18 + 0.75 * (1 - S.warn));
    seaU.uRings.value = S.rings; seaU.uRingCol.value.setRGB(0.49 + 0.51 * S.warn, 0.88 - 0.19 * S.warn, 0.69 - 0.57 * S.warn); seaU.uSweep.value = t * (0.9 + 1.4 * S.warn); seaU.uWarn.value = S.warn; seaU.uGold.value = S.gold;
    seaU.uDeep.value.setRGB(0.006 * (1 - S.night * 0.5), 0.042 * (1 - S.night * 0.7), 0.068 * (1 - S.night * 0.7));
    seaU.uCenter.value.set(camera.position.x, camera.position.z);
    stars.material.opacity = S.night;
    Y.nav.forEach((m, i) => { m.material.opacity = S.night; Y.navGlow[i].material.opacity = S.night * 0.9; });
    glowU.value = S.glow; Y.cabinLight.intensity = S.glow * 16;
    // ride the swell: heave, pitch and roll from the same waves the sea is drawn with
    const H = (x, z) => waveHeight(x + drift, z, t, S.amp * 0.6);
    const hb = H(8, 0), hs = H(-9, 0), hp = H(-1, -2.2), hst = H(-1, 2.2), hc = H(0, 0);
    const k = 1 - Math.exp(-dt * 2.5);
    boat.h += ((hb + hs + hc) / 3 * 0.75 - boat.h) * k; boat.p += (Math.atan2(hb - hs, 17) * 0.7 - boat.p) * k; boat.r += (Math.atan2(hp - hst, 4.4) * 0.45 - boat.r) * k;
    Y.yacht.position.y = boat.h + S.speed * 0.1; Y.yacht.rotation.z = boat.p + S.speed * 0.018; Y.yacht.rotation.x = boat.r;
    const xr = S.xray; Y.xray.visible = Y.engine.visible = Y.coolant.visible = xr > 0.01;
    Y.xrayU.uO.value = xr; Y.iron.opacity = xr; Y.flowU.uO.value = xr; Y.flowU.uT.value += dt * (1.2 - 0.8 * S.warn); Y.flowU.uWarn.value = S.warn;
    Y.solids.forEach(mt => { mt.transparent = xr > 0.001; mt.opacity = 1 - xr * 0.88; mt.depthWrite = xr < 0.5; });
    if (S.beforeRender) S.beforeRender(xr);
    // underwater pass only when the lens is near or below the surface
    const level = waveHeight(camera.position.x + drift, camera.position.z, t, S.amp);
    const needPost = camera.position.y < level + 2.5 || S.under > 0 || S.drops > 0.01;
    if (!needPost) { renderer.setRenderTarget(null); renderer.render(scene, camera); return; }
    renderer.getDrawingBufferSize(size);
    if (rt.width !== size.x || rt.height !== size.y) rt.setSize(size.x, size.y);
    renderer.setRenderTarget(rt); renderer.render(scene, camera); renderer.setRenderTarget(null);
    camera.updateMatrixWorld(); postU.uInvProj.value.copy(camera.projectionMatrixInverse); postU.uCamW.value.copy(camera.matrixWorld);
    postU.uNear.value = camera.near; postU.uFar.value = camera.far; postU.uLevel.value = level; postU.uT.value = t; postU.uExposure.value = S.exposure; postU.uSunY.value = Math.max(0, sun.y); postU.uWarn.value = S.warn; postU.uDrops.value = S.drops; postU.uAspect.value = size.x / size.y;
    renderer.render(postScene, postCam);
  }
  return { scene, camera, S, update, Y, rig, sea, seaU, waveHeight: (x, z) => waveHeight(x + drift, z, t, S.amp), surfaceY: (x, z, dtAhead = 0) => surfaceY(x, z, t + dtAhead, S.amp, drift) };
}
export { THREE, HULL, buildYacht, makeOceanWorld2, waveHeight };
