/* CampusNav DNSC: 3D view for index.html. Shows only the buildings (from /api/geojson), colored like the 2D map.
   Only a searched route or tour is drawn on top. Used by index.html through the Map3D object. Needs three.js (r128) + OrbitControls. */
const Map3D = (function () {
  const COL = { low: 0x2a9d3f, medium: 0xe8a200, high: 0xd63031 };
  const M_LAT = 110540, M_LON = 111320 * Math.cos(7.31 * Math.PI / 180);
  const ok = typeof THREE !== 'undefined' && THREE.OrbitControls;
  let T, R, S, cam, ctl, box, cv, tip, lab, ready = false, active = false, goal = null, showNames = true;
  let lon0 = 0, lat0 = 0, B = {}, meshes = [], crowd = {}, reach = new Set(), pickCb = null, order = [];
  let treeN = 0, lastKey = '';
  const dyn = [];                       // route / tour objects, removed by clear()
  const cdyn = [];                      // construction objects, rebuilt by setClosures()
  let notes = {};                       // building id -> construction text (shown in the hover tip)
  const v = ok ? new THREE.Vector3() : null;
  const X = c => [(c[0] - lon0) * M_LON, -(c[1] - lat0) * M_LAT];

  function hOf(n) {                     // heights are estimates (the map file has no floor data)
    n = n.toUpperCase();
    if (/COURT|OVAL|TRACK|PARKING|FIELD/.test(n)) return 0.5;
    if (/GRANDSTAND/.test(n)) return 4;
    if (/GUARD/.test(n)) return 3;
    if (/COTTAGE/.test(n)) return 3.5;
    if (/ACADEMIC|LABORATORY COMPLEX/.test(n)) return 15;
    if (/ADMIN|IC BUILDING|LIRC|LEARNING|DORMITORY|APARTMENT/.test(n)) return 11;
    if (/GYM/.test(n)) return 12;
    if (/CAFETERIA|CHAPEL|STUDENT CENTER|CLINIC/.test(n)) return 7;
    return 8;
  }

  // flat ribbons (a real width, unlike 1px GL lines): lists of [x,z] points
  function ribbons(lines, w, y, color) {
    const pos = [], idx = []; let n = 0;
    lines.forEach(pts => {
      for (let i = 0; i < pts.length - 1; i++) {
        const a = pts[i], b = pts[i + 1], dx = b[0] - a[0], dz = b[1] - a[1], L = Math.hypot(dx, dz);
        if (L < 1e-6) continue;
        const nx = -dz / L * w / 2, nz = dx / L * w / 2;
        pos.push(a[0] + nx, y, a[1] + nz, a[0] - nx, y, a[1] - nz, b[0] - nx, y, b[1] - nz, b[0] + nx, y, b[1] + nz);
        idx.push(n, n + 1, n + 2, n, n + 2, n + 3); n += 4;
      }
    });
    const g = new T.BufferGeometry();
    g.setAttribute('position', new T.Float32BufferAttribute(pos, 3)); g.setIndex(idx);
    return new T.Mesh(g, new T.MeshBasicMaterial({ color, side: T.DoubleSide }));
  }
  function joints(lines, w, y, color) {   // round caps so bends in a route have no gaps
    const grp = new T.Group(), geo = new T.CircleGeometry(w / 2, 12), mat = new T.MeshBasicMaterial({ color, side: T.DoubleSide });
    lines.forEach(pts => pts.forEach(p => { const m = new T.Mesh(geo, mat); m.rotation.x = -Math.PI / 2; m.position.set(p[0], y, p[1]); grp.add(m); }));
    return grp;
  }
  function dashes(pts, on, off) {         // split a polyline into dashes
    const out = []; let cur = [pts[0]], draw = true, left = on;
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1], L = Math.hypot(b[0] - a[0], b[1] - a[1]); let t = 0;
      while (L - t > left) {
        t += left; const p = [a[0] + (b[0] - a[0]) * t / L, a[1] + (b[1] - a[1]) * t / L];
        if (draw) { cur.push(p); out.push(cur); cur = []; } else cur = [p];
        draw = !draw; left = draw ? on : off;
      }
      left -= L - t; if (draw) cur.push(b);
    }
    if (draw && cur.length > 1) out.push(cur);
    return out;
  }
  function numSprite(n, x, z) {
    const c = document.createElement('canvas'); c.width = c.height = 64; const g = c.getContext('2d');
    g.fillStyle = '#6741d9'; g.beginPath(); g.arc(32, 32, 28, 0, 7); g.fill();
    g.lineWidth = 4; g.strokeStyle = '#fff'; g.stroke();
    g.fillStyle = '#fff'; g.font = 'bold 30px system-ui,Arial'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText(String(n), 32, 34);
    const s = new T.Sprite(new T.SpriteMaterial({ map: new T.CanvasTexture(c), depthTest: false }));
    s.scale.set(8, 8, 1); s.position.set(x, 10, z); s.renderOrder = 10; return s;
  }
  function hazard(x, y, z, color) {        // round warning sign with "!" that always faces the viewer
    const c = document.createElement('canvas'); c.width = c.height = 64; const g = c.getContext('2d');
    g.fillStyle = '#' + color.toString(16).padStart(6, '0'); g.beginPath(); g.arc(32, 32, 28, 0, 7); g.fill();
    g.lineWidth = 4; g.strokeStyle = '#fff'; g.stroke();
    g.fillStyle = '#fff'; g.font = 'bold 38px system-ui,Arial'; g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillText('!', 32, 35);
    const s = new T.Sprite(new T.SpriteMaterial({ map: new T.CanvasTexture(c), depthTest: false }));
    s.scale.set(7, 7, 1); s.position.set(x, y, z); s.renderOrder = 11; return s;
  }
  function dot(x, z, color) {
    const g = new T.Group();
    const o = new T.Mesh(new T.SphereGeometry(3, 16, 12), new T.MeshBasicMaterial({ color: 0xffffff }));
    const i = new T.Mesh(new T.SphereGeometry(2.3, 16, 12), new T.MeshBasicMaterial({ color }));
    g.add(o, i); g.position.set(x, 3, z); return g;
  }
  // ---- scenery helpers (trees are generated: the map file has no tree data) ----
  function rng(seed) { return function () { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
  function inPoly(x, z, P) { let c = false;
    for (let i = 0, j = P.length - 1; i < P.length; j = i++) { const a = P[i], b = P[j];
      if ((a[1] > z) !== (b[1] > z) && x < (b[0] - a[0]) * (z - a[1]) / (b[1] - a[1]) + a[0]) c = !c; } return c; }
  function dSeg(x, z, a, b) { const dx = b[0] - a[0], dz = b[1] - a[1], L = dx * dx + dz * dz;
    let t = L ? ((x - a[0]) * dx + (z - a[1]) * dz) / L : 0; t = Math.max(0, Math.min(1, t));
    return Math.hypot(x - a[0] - t * dx, z - a[1] - t * dz); }
  function makeTrees(rings, segs, bb) {      // scatter trees on open ground: not inside buildings, not on the walkways
    const r = rng(20261203), pts = [], STEP = 8, PAD = 70;
    const rb = rings.map(P => { let a = 1e9, b = -1e9, c = 1e9, d = -1e9; P.forEach(q => { a = Math.min(a, q[0]); b = Math.max(b, q[0]); c = Math.min(c, q[1]); d = Math.max(d, q[1]); }); return [a - 4, b + 4, c - 4, d + 4]; });
    for (let x = bb.x0 - PAD; x <= bb.x1 + PAD; x += STEP) for (let z = bb.z0 - PAD; z <= bb.z1 + PAD; z += STEP) {
      const px = x + (r() - 0.5) * STEP * 0.8, pz = z + (r() - 0.5) * STEP * 0.8, inside = px > bb.x0 && px < bb.x1 && pz > bb.z0 && pz < bb.z1;
      const ex = (px - (bb.x0 + bb.x1) / 2) / ((bb.x1 - bb.x0) / 2 + PAD), ez = (pz - (bb.z0 + bb.z1) / 2) / ((bb.z1 - bb.z0) / 2 + PAD), e = ex * ex + ez * ez;
      if (e > 1) continue;
      const fade = e < 0.55 ? 1 : 1 - (e - 0.55) / 0.45;
      if (r() > (inside ? 0.5 : 0.85) * fade) continue;
      let bad = false;
      for (let i = 0; i < rings.length && !bad; i++) { const q = rb[i]; if (px < q[0] || px > q[1] || pz < q[2] || pz > q[3]) continue;
        if (inPoly(px, pz, rings[i])) { bad = true; break; }
        for (let k = 0; k < rings[i].length; k++) if (dSeg(px, pz, rings[i][k], rings[i][(k + 1) % rings[i].length]) < 3.5) { bad = true; break; } }
      if (bad) continue;
      for (let i = 0; i < segs.length; i++) if (dSeg(px, pz, segs[i][0], segs[i][1]) < 4.5) { bad = true; break; }
      if (!bad) pts.push([px, pz, 0.8 + r() * 0.7, r()]);
    }
    return pts;
  }
  function add(o) { S.add(o); dyn.push(o); }
  function clear() { dyn.splice(0).forEach(o => S.remove(o)); }

  function focus(pts) {                   // smoothly move the camera to look at a set of [x,z] points
    let x0 = 1e9, x1 = -1e9, z0 = 1e9, z1 = -1e9;
    pts.forEach(p => { x0 = Math.min(x0, p[0]); x1 = Math.max(x1, p[0]); z0 = Math.min(z0, p[1]); z1 = Math.max(z1, p[1]); });
    const cx = (x0 + x1) / 2, cz = (z0 + z1) / 2, s = Math.max(x1 - x0, z1 - z0, 70);
    goal = { p: new T.Vector3(cx - s * 0.25, s * 1.05, cz + s * 0.95), t: new T.Vector3(cx, 0, cz) };
  }

  function init(gj, reachable, onPick) {
    if (!ok || ready) return;
    T = THREE; reach = reachable; pickCb = onPick;
    box = document.getElementById('map3d'); cv = document.getElementById('c3'); tip = document.getElementById('tip3'); lab = document.getElementById('lab3');
    const bs = gj.features.filter(f => f.properties.kind === 'building');
    let sx = 0, sy = 0, n = 0;
    bs.forEach(f => { const r = f.geometry.type === 'MultiPolygon' ? f.geometry.coordinates[0][0] : f.geometry.coordinates[0]; r.forEach(c => { sx += c[0]; sy += c[1]; n++; }); });
    lon0 = sx / n; lat0 = sy / n;

    R = new T.WebGLRenderer({ canvas: cv, antialias: true, alpha: true }); R.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    S = new T.Scene(); R.setClearColor(0x000000, 0); R.shadowMap.enabled = true; R.shadowMap.type = T.PCFSoftShadowMap;
    cam = new T.PerspectiveCamera(45, 1, 2, 3000);
    ctl = new T.OrbitControls(cam, cv); ctl.enableDamping = true; ctl.dampingFactor = 0.12; ctl.maxPolarAngle = Math.PI / 2.05; ctl.autoRotateSpeed = 1.2;
    S.add(new T.HemisphereLight(0xffffff, 0xaab29f, 0.6));
    const sun = new T.DirectionalLight(0xffffff, 0.5); sun.position.set(150, 300, 120); S.add(sun); S.add(sun.target);

    // buildings
    const all = [], rings = [];
    bs.forEach(f => {
      const p = f.properties, ring = f.geometry.type === 'MultiPolygon' ? f.geometry.coordinates[0][0] : f.geometry.coordinates[0];
      const pts = ring.map(X); pts.forEach(q => all.push(q));
      const shape = new T.Shape(pts.map(q => new T.Vector2(q[0], -q[1])));
      const h = hOf(p.name || ''); const g = new T.ExtrudeGeometry(shape, { depth: h, bevelEnabled: false }); g.rotateX(-Math.PI / 2);
      const m = new T.Mesh(g, new T.MeshLambertMaterial({ color: 0x999999 }));
      m.add(new T.LineSegments(new T.EdgesGeometry(g), new T.LineBasicMaterial({ color: 0x333333 })));
      m.userData = { id: p.id, name: p.name || '' }; m.castShadow = true; S.add(m); meshes.push(m); rings.push(pts);
      let ax = 0, az = 0; pts.forEach(q => { ax += q[0]; az += q[1]; }); ax /= pts.length; az /= pts.length;
      if (typeof labelSpot === 'function') { try { const sp = labelSpot(ring), c = X([sp.lon, sp.lat]); ax = c[0]; az = c[1]; } catch (e) {} }
      let area = 0; for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) area += pts[j][0] * pts[i][1] - pts[i][0] * pts[j][1];
      const el = document.createElement('div'); el.className = 'l3'; el.textContent = (p.name || '').trim(); lab.appendChild(el);
      const o = { id: p.id, m, el, anchor: new T.Vector3(ax, h + 1, az), area: Math.abs(area), chars: (p.name || '').length, pts, h };
      B[p.id] = o; order.push(o);
    });
    order.sort((a, b) => b.area - a.area);

    // ---- scenery: grass base, soft sky/fog, shadows and trees ----
    let bx0 = 1e9, bx1 = -1e9, bz0 = 1e9, bz1 = -1e9;
    all.forEach(q => { bx0 = Math.min(bx0, q[0]); bx1 = Math.max(bx1, q[0]); bz0 = Math.min(bz0, q[1]); bz1 = Math.max(bz1, q[1]); });
    const bb = { x0: bx0, x1: bx1, z0: bz0, z1: bz1 }, W = bx1 - bx0, D = bz1 - bz0, cx = (bx0 + bx1) / 2, cz = (bz0 + bz1) / 2, big = Math.max(W, D);
    S.fog = new T.Fog(0xe4ecde, big * 1.5, big * 3.4);
    const plane = (w, d, y, col, shadow, round) => { const m = new T.Mesh(round ? new T.CircleGeometry(1, 72) : new T.PlaneGeometry(w, d), new T.MeshLambertMaterial({ color: col }));
      m.rotation.x = -Math.PI / 2; m.position.set(cx, y, cz); if (round) m.scale.set(w / 2, d / 2, 1); m.receiveShadow = !!shadow; S.add(m); return m; };
    plane(6000, 6000, -0.3, 0xb3cc98, false);                 // wide ground that fades into the fog
    plane(W * 1.45 + 190, D * 1.45 + 190, -0.2, 0xa6c08b, false, true);   // darker edge of the campus
    plane(W * 1.45 + 160, D * 1.45 + 160, -0.1, 0xc2daa8, true, true);    // the campus lawn
    sun.position.set(cx + big * 0.5, big * 0.9, cz + big * 0.35); sun.target.position.set(cx, 0, cz); sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048); sun.shadow.bias = -0.0004; sun.shadow.normalBias = 0.4;
    const sc = sun.shadow.camera; sc.left = -big * 0.8; sc.right = big * 0.8; sc.top = big * 0.8; sc.bottom = -big * 0.8; sc.near = 10; sc.far = big * 3; sc.updateProjectionMatrix();
    const segs = []; gj.features.filter(f => f.properties.kind === 'edge').forEach(f => { const c = f.geometry.coordinates.map(X); for (let i = 0; i < c.length - 1; i++) segs.push([c[i], c[i + 1]]); });
    // trees: positions traced from the satellite picture (static/trees.json). If that file is missing, a generated layout is used.
    const trees = new T.Group(); S.add(trees);
    const trunkG = new T.CylinderGeometry(0.22, 0.3, 1, 6); trunkG.translate(0, 0.5, 0);
    const coneG = new T.ConeGeometry(1, 1, 7); coneG.translate(0, 0.5, 0);
    const ballG = new T.IcosahedronGeometry(1, 1);
    const pal = [0x5f9a4f, 0x6aa557, 0x4f8a45, 0x74ad5e, 0x58934b], pal2 = [0x3f7a48, 0x468350, 0x386f42];
    function buildTrees(tp) {
      tp = tp.filter(t => { for (let i = 0; i < rings.length; i++) if (inPoly(t[0], t[1], rings[i])) return false;     // safety: never inside a building
        for (let i = 0; i < segs.length; i++) if (dSeg(t[0], t[1], segs[i][0], segs[i][1]) < 2.5) return false; return true; });
      treeN = tp.length;
      const round = tp.filter(t => t[3] < 0.55), pine = tp.filter(t => t[3] >= 0.55);
      const trunks = new T.InstancedMesh(trunkG, new T.MeshLambertMaterial({ color: 0x6b4f35 }), Math.max(1, tp.length));
      const balls = new T.InstancedMesh(ballG, new T.MeshLambertMaterial({ color: 0xffffff }), Math.max(1, round.length));
      const cones = new T.InstancedMesh(coneG, new T.MeshLambertMaterial({ color: 0xffffff }), Math.max(1, pine.length));
      const dm = new T.Object3D(), tc = new T.Color();
      tp.forEach((t, i) => { dm.position.set(t[0], 0, t[1]); dm.rotation.set(0, 0, 0); dm.scale.set(t[2], 2.4 * t[2], t[2]); dm.updateMatrix(); trunks.setMatrixAt(i, dm.matrix); });
      round.forEach((t, i) => { dm.position.set(t[0], 4.2 * t[2], t[1]); dm.scale.set(3.1 * t[2], 2.6 * t[2], 3.1 * t[2]); dm.updateMatrix(); balls.setMatrixAt(i, dm.matrix);
        balls.setColorAt(i, tc.setHex(pal[Math.floor(t[3] * 997) % pal.length])); });
      pine.forEach((t, i) => { dm.position.set(t[0], 1.6 * t[2], t[1]); dm.scale.set(2.4 * t[2], 7.6 * t[2], 2.4 * t[2]); dm.updateMatrix(); cones.setMatrixAt(i, dm.matrix);
        cones.setColorAt(i, tc.setHex(pal2[Math.floor(t[3] * 997) % pal2.length])); });
      trunks.count = tp.length; balls.count = round.length; cones.count = pine.length;
      [trunks, balls, cones].forEach(m => { m.castShadow = true; m.frustumCulled = false; trees.add(m); });
    }
    fetch('/static/trees.json').then(r => { if (!r.ok) throw 0; return r.json(); })
      .then(j => buildTrees(j.trees.map(t => { const q = X([t[0], t[1]]); return [q[0], q[1], t[2], t[3]]; })))
      .catch(() => buildTrees(makeTrees(rings, segs, bb)));

    // first camera position: whole campus
    window.__m3all = all; goal = null; fitAll();

    // mouse
    const ray = new T.Raycaster(), mv = new T.Vector2(); let down = null;
    const pick = e => { const r = cv.getBoundingClientRect(); mv.set((e.clientX - r.left) / r.width * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
      ray.setFromCamera(mv, cam); const h = ray.intersectObjects(meshes, false); return h.length ? h[0].object.userData : null; };
    cv.addEventListener('pointermove', e => {
      const u = pick(e); if (!u) { tip.style.display = 'none'; return; }
      const c = crowd[u.id]; tip.innerHTML = (c ? `${u.name}<br>${c.count}/${c.capacity} people (${c.level})` : u.name) + (notes[u.id] ? '<br>&#128679; ' + notes[u.id] : '');
      const r = box.getBoundingClientRect(); tip.style.display = 'block'; tip.style.left = (e.clientX - r.left + 14) + 'px'; tip.style.top = (e.clientY - r.top + 14) + 'px';
    });
    cv.addEventListener('pointerleave', () => { tip.style.display = 'none'; });
    cv.addEventListener('pointerdown', e => { down = [e.clientX, e.clientY]; goal = null; });
    cv.addEventListener('pointerup', e => {
      if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 5) return;
      const u = pick(e); if (u && reach.has(u.id) && pickCb) pickCb(u.id);
    });
    document.getElementById('b3top').onclick = e => { e.preventDefault(); const a = window.__m3all; let x0 = 1e9, x1 = -1e9, z0 = 1e9, z1 = -1e9; a.forEach(p => { x0 = Math.min(x0, p[0]); x1 = Math.max(x1, p[0]); z0 = Math.min(z0, p[1]); z1 = Math.max(z1, p[1]); });
      goal = { p: new T.Vector3((x0 + x1) / 2, Math.max(x1 - x0, z1 - z0) * 1.3, (z0 + z1) / 2 + 1), t: new T.Vector3((x0 + x1) / 2, 0, (z0 + z1) / 2) }; };
    document.getElementById('b3rot').onchange = e => { ctl.autoRotate = e.target.checked; };
    const lyr = document.getElementById('lyr3'), openC = 'leaflet-control-layers-expanded';
    lyr.addEventListener('mouseenter', () => lyr.classList.add(openC)); lyr.addEventListener('mouseleave', () => lyr.classList.remove(openC));
    lyr.querySelector('a').addEventListener('click', e => { e.preventDefault(); lyr.classList.toggle(openC); });
    document.getElementById('b3trees').onchange = e => { trees.visible = e.target.checked; };
    document.getElementById('b3names').onchange = e => { showNames = e.target.checked; layoutLabels(); };
    if (window.ResizeObserver) new ResizeObserver(resize).observe(box);
    ready = true; setCrowd(crowd); setClosures(closuresData); resize(); loop();
  }
  function fitAll() {
    const a = window.__m3all; if (!a) return; let x0 = 1e9, x1 = -1e9, z0 = 1e9, z1 = -1e9;
    a.forEach(p => { x0 = Math.min(x0, p[0]); x1 = Math.max(x1, p[0]); z0 = Math.min(z0, p[1]); z1 = Math.max(z1, p[1]); });
    const cx = (x0 + x1) / 2, cz = (z0 + z1) / 2, s = Math.max(x1 - x0, z1 - z0);
    // default view = straight-down top view (same as the "Top" button); drag to tilt and rotate
    cam.position.set(cx, s * 1.3, cz + 1); ctl.target.set(cx, 0, cz); ctl.update();
  }
  function resize() {
    if (!ready || !box.clientWidth) return;
    R.setSize(box.clientWidth, box.clientHeight, false); cam.aspect = box.clientWidth / box.clientHeight; cam.updateProjectionMatrix();
  }
  function layoutLabels() {                // same idea as the 2D labels: big buildings first, skip a name that would overlap
    if (!ready) return;
    const w = box.clientWidth, h = box.clientHeight, placed = [];
    order.forEach(o => {
      if (!showNames) { o.el.style.display = 'none'; return; }
      v.copy(o.anchor).project(cam);
      if (v.z > 1 || Math.abs(v.x) > 1.05 || Math.abs(v.y) > 1.05) { o.el.style.display = 'none'; return; }
      const x = (v.x + 1) / 2 * w, y = (1 - v.y) / 2 * h, d = cam.position.distanceTo(o.anchor);
      const fs = Math.max(8, Math.min(14, 5200 / d));
      const lines = Math.max(1, Math.ceil(o.chars * 0.66 / 9)), bw = Math.min(o.chars, 13) * 0.68 * fs + 6, bh = lines * 1.15 * fs + 4;
      const b = { x: x - bw / 2, y: y - bh / 2, w: bw, h: bh };
      const hit = placed.some(p => b.x < p.x + p.w + 2 && b.x + b.w + 2 > p.x && b.y < p.y + p.h + 2 && b.y + b.h + 2 > p.y);
      if (hit) { o.el.style.display = 'none'; return; }
      placed.push(b); o.el.style.display = 'block'; o.el.style.fontSize = fs + 'px';
      o.el.style.left = x + 'px'; o.el.style.top = y + 'px';
    });
  }
  function loop() {
    requestAnimationFrame(loop);
    if (ready) updateWalker();
    if (!active) return;
    if (goal) { cam.position.lerp(goal.p, 0.1); ctl.target.lerp(goal.t, 0.1); if (cam.position.distanceTo(goal.p) < 0.5) goal = null; }
    ctl.update(); R.render(S, cam);
    const k = [cam.position.x, cam.position.y, cam.position.z, ctl.target.x, ctl.target.z].map(n => n.toFixed(1)).join() + box.clientWidth + showNames;
    if (k !== lastKey) { lastKey = k; layoutLabels(); }
  }

  function setCrowd(c) {
    crowd = c || {}; if (!ready) return;
    Object.keys(B).forEach(id => { const o = B[id], k = crowd[id];
      o.m.material.color.setHex(k ? COL[k.level] : 0x999999);
      o.m.material.transparent = !reach.has(id); o.m.material.opacity = reach.has(id) ? 1 : 0.55; });
  }
  // Construction notices from /api/closures: closed paths (solid red), slow paths (amber dashes), closed / partly closed buildings (tinted roof + warning sign)
  let closuresData = [];
  function setClosures(list) {
    closuresData = list || []; notes = {};
    if (!ready) return;
    cdyn.splice(0).forEach(o => S.remove(o));
    const put = o => { S.add(o); cdyn.push(o); };
    closuresData.forEach(c => {
      const col = c.status === 'closed' ? 0xb3261e : 0xe8a200;
      const text = typeof closureText === 'function' ? esc(closureText(c)) : '';
      if (c.kind === 'building') {
        const o = B[c.edge_id]; if (!o) return;
        notes[c.edge_id] = text;
        const g = new T.ShapeGeometry(new T.Shape(o.pts.map(q => new T.Vector2(q[0], -q[1])))); g.rotateX(-Math.PI / 2);
        const roof = new T.Mesh(g, new T.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.6, side: T.DoubleSide }));
        roof.position.y = o.h + 0.25; put(roof);
        put(hazard(o.anchor.x, o.h + 7, o.anchor.z, col));
      } else {
        const pts = c.coordinates.map(X);
        if (c.status === 'closed') { put(ribbons([pts], 2.6, 0.6, col)); put(joints([pts], 2.6, 0.6, col)); }
        else dashes(pts, 4, 3).forEach(l => put(ribbons([l], 2.6, 0.6, col)));
        const mid = pts[Math.floor(pts.length / 2)]; put(hazard(mid[0], 6, mid[1], col));
      }
    });
  }
  // ---- walker: a little person who walks along the route (simulation) or stands where the device is (GPS) ----
  let walker = null, wPts = [], wCum = [], wTotal = 0, wTarget = null, wPhase = 0, wAmp = 0, wHead = 0, wHeadT = 0, camMode = 'free', wPrev = null;   // camMode: 'top' (above, follows), 'first' (first person), 'free'
  function makeWalker() {
    const g = new T.Group(), fig = new T.Group(), mat = c => new T.MeshLambertMaterial({ color: c });
    const part = (geo, c, x, y, z) => { const m = new T.Mesh(geo, mat(c)); m.position.set(x, y, z); m.castShadow = true; fig.add(m); return m; };
    const limb = (w, h, d, c, x, y) => { const piv = new T.Group(); piv.position.set(x, y, 0); const geo = new T.BoxGeometry(w, h, d); geo.translate(0, -h / 2, 0);
      const m = new T.Mesh(geo, mat(c)); m.castShadow = true; piv.add(m); fig.add(piv); return piv; };
    part(new T.BoxGeometry(0.46, 0.62, 0.26), 0x1a73e8, 0, 1.16, 0);          // body
    part(new T.SphereGeometry(0.16, 14, 12), 0xf1c27d, 0, 1.63, 0);           // head
    part(new T.SphereGeometry(0.175, 14, 8, 0, Math.PI * 2, 0, Math.PI / 2), 0x3b2a1a, 0, 1.65, -0.01);   // hair
    part(new T.BoxGeometry(0.34, 0.42, 0.14), 0xe8a200, 0, 1.2, -0.2);        // backpack (shows which way is the back)
    fig.userData = { legL: limb(0.17, 0.85, 0.2, 0x2f3a4f, -0.12, 0.85), legR: limb(0.17, 0.85, 0.2, 0x2f3a4f, 0.12, 0.85),
      armL: limb(0.13, 0.6, 0.15, 0x1a73e8, -0.31, 1.44), armR: limb(0.13, 0.6, 0.15, 0x1a73e8, 0.31, 1.44) };
    fig.scale.setScalar(2.4);                                                  // bigger than life so it can be seen from the campus view
    g.add(fig);
    const ring = new T.Mesh(new T.RingGeometry(1.7, 2.2, 32), new T.MeshBasicMaterial({ color: 0x1a73e8, transparent: true, opacity: 0.8, side: T.DoubleSide }));
    ring.rotation.x = -Math.PI / 2; ring.position.y = 0.1; g.add(ring);
    const arrow = new T.Mesh(new T.ConeGeometry(0.8, 1.6, 14), new T.MeshBasicMaterial({ color: 0x1a73e8 })); arrow.rotation.x = Math.PI; arrow.position.y = 7.5; g.add(arrow);
    g.userData = { fig, ring, arrow };
    return g;
  }
  function ensureWalker() { if (!walker) { walker = makeWalker(); S.add(walker); wPrev = null; } return walker; }
  function removeWalker() { if (walker && S) S.remove(walker); walker = null; wPts = []; wCum = []; wTotal = 0; wTarget = null; wPrev = null; wAmp = 0; }
  function setWalker(coords) {                 // coords = [[lon, lat], ...] = the found route; the walker waits at the start
    if (!ready) return; removeWalker();
    wPts = coords.map(X); wCum = [0];
    for (let i = 1; i < wPts.length; i++) wCum.push(wCum[i - 1] + Math.hypot(wPts[i][0] - wPts[i - 1][0], wPts[i][1] - wPts[i - 1][1]));
    wTotal = wCum[wCum.length - 1]; if (wPts.length < 2) return;
    ensureWalker(); moveWalker(0, true);
  }
  function aim(x, z, dx, dz, snap) {
    wTarget = { x, z }; if (dx || dz) wHeadT = Math.atan2(dx, dz);
    if (snap || !wPrev) {
      walker.position.set(x, 0.4, z); wHead = wHeadT; walker.rotation.y = wHead; wPrev = walker.position.clone();
      if (camMode === 'top') goal = topGoal(x, z);          // the walker jumped (start / restart / replay): bring the camera with it
    }
  }
  function moveWalker(d, snap) {               // d = meters walked along the route
    if (!ready || !walker || wPts.length < 2) return;
    d = Math.max(0, Math.min(wTotal, d)); let i = 1; while (i < wCum.length - 1 && wCum[i] < d) i++;
    const a = wPts[i - 1], b = wPts[i], seg = wCum[i] - wCum[i - 1], t = seg ? (d - wCum[i - 1]) / seg : 0;
    aim(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, b[0] - a[0], b[1] - a[1], snap);
  }
  function placeWalker(lon, lat, headingDeg, snap) {   // real device position; headingDeg = compass degrees or null
    if (!ready) return; ensureWalker(); const p = X([lon, lat]), h = headingDeg == null ? null : headingDeg * Math.PI / 180;
    aim(p[0], p[1], h == null ? 0 : Math.sin(h), h == null ? 0 : -Math.cos(h), snap);
  }
  function topGoal(x, z) { return { p: new T.Vector3(x, 95, z + 1), t: new T.Vector3(x, 0, z) }; }
  function setCamMode(m) {
    if (m === camMode) return;
    camMode = m; goal = null;
    if (walker) walker.visible = true; if (ctl) ctl.enabled = true;
    if (m === 'top' && walker) goal = topGoal(walker.position.x, walker.position.z);
    if (m === 'first' && ctl) ctl.enabled = false;
  }
  function updateWalker() {
    if (!walker || !wTarget) return;
    const p = walker.position, px = p.x, pz = p.z, nx = px + (wTarget.x - px) * 0.3, nz = pz + (wTarget.z - pz) * 0.3, sp = Math.hypot(nx - px, nz - pz);
    p.set(nx, 0.4, nz);
    let dh = wHeadT - wHead; dh = Math.atan2(Math.sin(dh), Math.cos(dh)); wHead += dh * 0.2; walker.rotation.y = wHead;
    if (sp > 0.005) { wPhase += Math.min(0.9, sp * 2.6); wAmp = Math.min(1, wAmp + 0.25); } else wAmp *= 0.85;
    const u = walker.userData.fig.userData, s = Math.sin(wPhase) * 0.8 * wAmp;
    u.legL.rotation.x = s; u.legR.rotation.x = -s; u.armL.rotation.x = -s * 0.9; u.armR.rotation.x = s * 0.9;
    walker.userData.fig.position.y = Math.abs(Math.cos(wPhase)) * 0.08 * wAmp;
    const tm = performance.now() / 300; walker.userData.arrow.position.y = 7.5 + Math.sin(tm) * 0.5; walker.userData.ring.scale.setScalar(1 + Math.sin(tm) * 0.08);
    walker.visible = camMode !== 'first';
    if (camMode === 'first') {
      goal = null; const h = wHead, sx = Math.sin(h), cz = Math.cos(h);
      cam.position.set(p.x + sx * 0.6, 3.6, p.z + cz * 0.6); ctl.target.set(p.x + sx * 12, 2.8, p.z + cz * 12);
    } else if (camMode === 'top' && goal) { goal = topGoal(p.x, p.z);      // still flying in: aim at where the walker is now
    } else if (camMode === 'top' && wPrev) { const dx = p.x - wPrev.x, dz = p.z - wPrev.z; cam.position.x += dx; cam.position.z += dz; ctl.target.x += dx; ctl.target.z += dz; }
    if (wPrev) wPrev.copy(p);
  }
  function setRoute(d) {
    if (!ready) return; clear();
    if (d.normal_coordinates) dashes(d.normal_coordinates.map(X), 3, 3).forEach(l => { const m = ribbons([l], 2.2, 0.3, 0xffffff); add(m); });
    const pts = d.coordinates.map(X);
    add(ribbons([pts], 3, 0.5, 0xe03131)); add(joints([pts], 3, 0.5, 0xe03131));
    add(dot(pts[0][0], pts[0][1], 0x2a9d3f)); add(dot(pts[pts.length - 1][0], pts[pts.length - 1][1], 0xe03131));
    focus(pts.concat((d.normal_coordinates || []).map(X)));
  }
  function setTour(d) {
    if (!ready) return; clear(); const all = [];
    d.legs.forEach((leg, i) => {
      const pts = leg.coordinates.map(X); pts.forEach(p => all.push(p));
      add(ribbons([pts], 3, 0.5, 0x6741d9)); add(joints([pts], 3, 0.5, 0x6741d9));
      if (i === 0) add(numSprite(1, pts[0][0], pts[0][1]));
      add(numSprite(i + 2, pts[pts.length - 1][0], pts[pts.length - 1][1]));
    });
    focus(all);
  }
  function show() { active = true; lastKey = ''; if (ready) { resize(); } }
  function hide() { active = false; }
  return { get treeCount() { return treeN; }, available: !!ok, init, setCrowd, setClosures, setRoute, setTour, setWalker, removeWalker, moveWalker, placeWalker, setCamMode, get hasWalker() { return !!walker; }, clear: () => { if (ready) clear(); }, show, hide };
})();