// Checks the corner-square detection and page straightening in static/scan.js. Run: node test_scan.js
const assert = require('assert');
const Scan = require('./static/scan.js');

const W = 900, H = 1250;

// A synthetic photo: paper at an angle, four black markers, plus things that must not be mistaken for markers
function photo(markers, { sideways = false } = {}) {
  const g = new Uint8Array(W * H).fill(235);  // paper
  const rect = (x0, y0, w, h, v) => {
    for (let y = Math.max(0, y0); y < Math.min(H, y0 + h); y++) for (let x = Math.max(0, x0); x < Math.min(W, x0 + w); x++) g[y * W + x] = v;
  };
  for (const [x, y] of markers) rect(Math.round(x - 15), Math.round(y - 15), 30, 30, 10);
  rect(0, 0, 12, H, 40);                // dark table edge along the side of the photo
  rect(150, 300, 600, 2, 60);           // ruled line on the form
  rect(440, 640, 14, 14, 20);           // a filled-in tick box in the middle
  for (let i = 0; i < 40; i++) rect(200 + i * 12, 500, 6, 18, 50);  // handwriting-ish strokes
  return g;
}

// 1. finds the four markers in page order, ignoring the distractors
const truth = [[110, 90], [800, 120], [840, 1150], [70, 1110]];  // TL, TR, BR, BL (photo taken at an angle)
const found = Scan.findMarkers(photo(truth), W, H);
assert.ok(found, 'markers should be found');
found.forEach(([x, y], i) => assert.ok(Math.hypot(x - truth[i][0], y - truth[i][1]) < 1.5, `marker ${i} at ${x},${y}`));

// 2. a page with a missing marker is rejected rather than guessed
assert.strictEqual(Scan.findMarkers(photo(truth.slice(0, 3)), W, H), null, 'three markers must not be enough');

// 3. the homography maps the output corners exactly onto the markers
const OW = Scan.SPAN_MM[0] * Scan.PX_PER_MM, OH = Scan.SPAN_MM[1] * Scan.PX_PER_MM;
const Hm = Scan.homography(truth, [[0, 0], [OW, 0], [OW, OH], [0, OH]]);
[[0, 0], [OW, 0], [OW, OH], [0, OH]].forEach(([x, y], i) => {
  const [u, v] = Scan.project(Hm, x, y);
  assert.ok(Math.hypot(u - truth[i][0], v - truth[i][1]) < 1e-6, `corner ${i} maps to ${u},${v}`);
});

// 4. straightening puts a mark drawn at the page centre at the centre of the output
const g = photo(truth);
const [cx, cy] = Scan.project(Hm, OW / 2, OH / 2);
for (let y = Math.round(cy) - 4; y <= Math.round(cy) + 4; y++) for (let x = Math.round(cx) - 4; x <= Math.round(cx) + 4; x++) g[y * W + x] = 0;
const out = Scan.warp(g, W, H, found);
assert.strictEqual(out.w, OW); assert.strictEqual(out.h, OH);
assert.ok(out.g[Math.round(OH / 2) * OW + Math.round(OW / 2)] < 60, 'centre mark should land in the centre');
assert.ok(out.g[Math.round(OH / 4) * OW + Math.round(OW / 4)] > 200, 'blank paper should stay light');

// 5. a photo taken sideways still comes out with the long side vertical
const side = [[50, 350], [850, 330], [860, 880], [40, 900]];  // page lying on its side: wider than tall
assert.ok(Math.hypot(800, 20) > Math.hypot(10, 550), 'test setup: page is sideways');
const sideFound = Scan.findMarkers(photo(side), W, H);
assert.ok(sideFound, 'sideways markers should be found');
const d = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
assert.ok(d(sideFound[0], sideFound[3]) > d(sideFound[0], sideFound[1]), 'long side should map to the vertical');

console.log('scan tests passed');
