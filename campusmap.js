/* CampusNav DNSC: map pieces shared by the navigator (index.html) and the admin heat map (admin.html),
   so both pages open on the same view, with the same base layers and the same building name labels. */

// Default view and base layers (Satellite / Street map). Returns { map, layerCtl }.
function createCampusMap() {
  const map = L.map('map', { maxZoom: 21 }).setView([7.3139, 125.6706], 18);
  const sat = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    { maxZoom: 21, maxNativeZoom: 18, attribution: 'Imagery &copy; Esri' });
  const osm = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',
    { maxZoom: 21, maxNativeZoom: 19, attribution: '&copy; OpenStreetMap contributors' });
  sat.addTo(map);
  map.getContainer().style.background = '#dfe8d8';   // shown instead of the map pictures when offline
  const layerCtl = L.control.layers({ 'Satellite': sat, 'Street map': osm }).addTo(map);
  return { map, layerCtl };
}

// ===== Building name labels: centered in the shape, fitted to its size, scaling with zoom =====
const M_LAT = 110540, M_LON = 111320 * Math.cos(7.31 * Math.PI / 180);
const MPP18 = 156543.03 * Math.cos(7.31 * Math.PI / 180) / 262144;   // meters per pixel at zoom 18

function chord(P, x, y, alongX) {            // length of the shape through (x, y), measured along x or y
  const hits = [];
  for (let i = 0, j = P.length - 1; i < P.length; j = i++) {
    const [xi, yi] = alongX ? P[i] : [P[i][1], P[i][0]], [xj, yj] = alongX ? P[j] : [P[j][1], P[j][0]];
    const yy = alongX ? y : x, xx = alongX ? x : y;
    if ((yi > yy) !== (yj > yy)) hits.push((xj - xi) * (yy - yi) / (yj - yi) + xi);
  }
  hits.sort((a, b) => a - b);
  const xx = alongX ? x : y;
  for (let k = 0; k + 1 < hits.length; k += 2) if (hits[k] <= xx && xx <= hits[k + 1]) return hits[k + 1] - hits[k];
  return 0;
}

function labelSpot(ring) {                   // visual center of the building + room available for text (meters)
  const P = ring.map(c => [c[0] * M_LON, c[1] * M_LAT]);
  const inside = (x, y) => { let c = false;
    for (let i = 0, j = P.length - 1; i < P.length; j = i++) { const [xi, yi] = P[i], [xj, yj] = P[j];
      if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) c = !c; } return c; };
  const dist = (x, y) => { let d = Infinity;
    for (let i = 0, j = P.length - 1; i < P.length; j = i++) { const [x1, y1] = P[j], [x2, y2] = P[i], dx = x2 - x1, dy = y2 - y1;
      const t = Math.max(0, Math.min(1, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy || 1)));
      d = Math.min(d, Math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))); } return d; };
  const xs = P.map(p => p[0]), ys = P.map(p => p[1]);
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys), best = null;
  for (let pass = 0; pass < 3; pass++) {
    const N = 20;
    for (let i = 0; i <= N; i++) for (let j = 0; j <= N; j++) {
      const x = x0 + (x1 - x0) * i / N, y = y0 + (y1 - y0) * j / N;
      if (!inside(x, y)) continue;
      const d = dist(x, y);
      if (!best || d > best.d) best = { x, y, d };
    }
    if (!best) break;
    const sx = (x1 - x0) / N, sy = (y1 - y0) / N;
    x0 = best.x - sx; x1 = best.x + sx; y0 = best.y - sy; y1 = best.y + sy;
  }
  if (!best) best = { x: (Math.min(...xs) + Math.max(...xs)) / 2, y: (Math.min(...ys) + Math.max(...ys)) / 2, d: 0 };
  return { lat: best.y / M_LAT, lon: best.x / M_LON, w: chord(P, best.x, best.y, true), h: chord(P, best.x, best.y, false) };
}

function fitLabel(name, wMeters, hMeters) {  // biggest font (px at zoom 18) whose wrapped text fits inside the shape
  const words = name.trim().split(/\s+/), longest = Math.max(...words.map(w => w.length));
  const W = wMeters / MPP18 * 0.92, H = hMeters / MPP18 * 0.92;
  const wrap = maxChars => wrapName(name, maxChars);
  for (let f = 10; f >= 1.5; f -= 0.5) {
    const maxChars = Math.floor(W / (0.70 * f));
    if (maxChars < longest) continue;
    const lines = wrap(maxChars);
    if (lines.length * 1.2 * f <= H) return { f, lines };
  }
  return { f: 1.5, lines: wrap(14) };
}

function wrapName(name, maxChars) {          // greedy word wrap
  const lines = []; let cur = '';
  for (const w of name.trim().split(/\s+/)) {
    if (!cur) cur = w; else if ((cur + ' ' + w).length <= maxChars) cur += ' ' + w; else { lines.push(cur); cur = w; }
  }
  if (cur) lines.push(cur); return lines;
}

// Decide where every label goes on screen at this zoom. Big buildings are placed first, in the middle of the shape.
// A label that would hit another one is moved just beside its building (the page draws a thin leader line).
function placeLabels(recs, zoom, toPx) {
  const zs = Math.pow(2, zoom - 18), placed = [], out = [];
  const dirs = [[0, -1], [0, 1], [1, 0], [-1, 0], [1, -1], [-1, -1], [1, 1], [-1, 1]];
  recs.slice().sort((a, b) => b.area - a.area).forEach(r => {
    const fs = Math.max(8, Math.min(r.f * zs, 22));
    const lines = r.f * zs >= 8 ? r.lines : wrapName(r.name, 12);
    const w = Math.max(...lines.map(l => l.length)) * 0.68 * fs + 0.6 * fs, h = lines.length * 1.12 * fs + 0.3 * fs;
    const c = toPx(r.lat, r.lon), cand = [[0, 0]];
    for (let k = 0; k < 4; k++) dirs.forEach(([ux, uy]) => cand.push([ux * (ux ? w / 2 + 3 + 7 * k : 0), uy * (uy ? h / 2 + 3 + 7 * k : 0)]));
    let pick = null;
    for (const [dx, dy] of cand) {
      const b = { x: c.x + dx - w / 2, y: c.y + dy - h / 2, w, h };
      if (!placed.some(p => b.x < p.x + p.w + 2 && b.x + b.w + 2 > p.x && b.y < p.y + p.h + 2 && b.y + b.h + 2 > p.y)) { pick = { b, dx, dy }; break; }
    }
    if (pick) placed.push(pick.b);
    out.push({ r, fs, lines, dx: pick ? pick.dx : 0, dy: pick ? pick.dy : 0, shown: !!pick });
  });
  return out;
}

// Building name labels (the "Building names" layer): centered in each building, moved beside it when crowded.
function addBuildingLabels(map, layerCtl, gj) {
  const labelRecs = [], labelLayer = L.layerGroup();
  gj.features.filter(f => f.properties.kind === 'building' && f.properties.name).forEach(f => {
    const ring = f.geometry.type === 'MultiPolygon' ? f.geometry.coordinates[0][0] : f.geometry.coordinates[0];
    const sp = labelSpot(ring), t = fitLabel(f.properties.name, sp.w, sp.h);
    const m = L.marker([sp.lat, sp.lon], { interactive: false, keyboard: false,
      icon: L.divIcon({ className: 'bldg-label', html: '<svg><line x1="0" y1="0" x2="0" y2="0"/><circle cx="0" cy="0" r="1.8"/></svg><span class="t"></span>', iconSize: [0, 0] }) });
    labelLayer.addLayer(m);
    labelRecs.push({ m, name: f.properties.name, f: t.f, lines: t.lines, area: sp.w * sp.h, lat: sp.lat, lon: sp.lon });
  });
  labelLayer.addTo(map);
  layerCtl.addOverlay(labelLayer, 'Building names');
  const updateLabels = () => {
    const out = placeLabels(labelRecs, map.getZoom(), (la, lo) => map.latLngToContainerPoint([la, lo]));
    out.forEach(o => {
      const el = o.r.m.getElement(); if (!el) return;
      el.classList.toggle('lbl-hide', !o.shown);
      const t = el.querySelector('.t'), moved = o.dx || o.dy;
      t.innerHTML = o.lines.join('<br>'); t.style.fontSize = o.fs + 'px';
      t.style.transform = 'translate(calc(-50% + ' + o.dx + 'px), calc(-50% + ' + o.dy + 'px))';
      el.querySelector('line').setAttribute('x2', o.dx); el.querySelector('line').setAttribute('y2', o.dy);
      el.querySelector('svg').style.display = moved ? 'block' : 'none';
    });
  };
  map.on('zoomend overlayadd', updateLabels); updateLabels();
}


// ---- construction notices (shared by the navigator and the admin map) ----
function esc(t) {                              // admin-typed text must never be inserted as HTML
  return String(t == null ? '' : t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
const CLOSURE_STYLE = {
  closed: { color: '#b3261e', weight: 8, opacity: 0.95, dashArray: '2 10', lineCap: 'round' },
  slow:   { color: '#e8a200', weight: 8, opacity: 0.95, dashArray: '10 8' }
};
function closureText(c) {                      // "Closed: pipe repair (until 2026-12-20)"
  return (c.status === 'closed' ? 'Closed' : 'Narrow / slow') + ': ' + (c.reason || 'construction') + (c.until ? ' (until ' + c.until + ')' : '');
}