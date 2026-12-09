// Straighten a photo of the paper intake form (form.html) using its four black corner squares,
// so the AI gets a flat, cropped, upright-ish page. Pure functions work on grayscale arrays,
// so they can be tested in Node; prepare() is the browser wrapper.
const Scan = (() => {
  const SPAN_MM = [184, 271];  // distance between marker centres on the printed A4 form (form.html)
  const PX_PER_MM = 7;         // output resolution

  function toGray(rgba, w, h) {
    const g = new Uint8Array(w * h);
    for (let i = 0, j = 0; j < g.length; i += 4, j++) g[j] = (rgba[i] * 299 + rgba[i + 1] * 587 + rgba[i + 2] * 114) / 1000;
    return g;
  }

  // Otsu's method: the threshold that best splits dark ink from light paper
  function otsu(g) {
    const hist = new Float64Array(256);
    for (const v of g) hist[v]++;
    let sum = 0;
    for (let t = 0; t < 256; t++) sum += t * hist[t];
    let sumB = 0, wB = 0, best = -1, thr = 127;
    for (let t = 0; t < 256; t++) {
      wB += hist[t];
      if (!wB) continue;
      const wF = g.length - wB;
      if (!wF) break;
      sumB += t * hist[t];
      const between = wB * wF * (sumB / wB - (sum - sumB) / wF) ** 2;
      if (between > best) { best = between; thr = t; }
    }
    return thr;
  }

  // Solid, roughly square dark blobs: the corner markers (and anything that looks like one)
  function squareBlobs(g, w, h) {
    const thr = otsu(g), seen = new Uint8Array(w * h), out = [], stack = [];
    const minArea = w * h * 0.00008, maxArea = w * h * 0.02;
    for (let s = 0; s < g.length; s++) {
      if (seen[s] || g[s] > thr) continue;
      let n = 0, sx = 0, sy = 0, x0 = w, x1 = 0, y0 = h, y1 = 0;
      seen[s] = 1;
      stack.push(s);
      while (stack.length) {
        const p = stack.pop(), x = p % w, y = (p - x) / w;
        n++; sx += x; sy += y;
        if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y;
        if (x > 0 && !seen[p - 1] && g[p - 1] <= thr) { seen[p - 1] = 1; stack.push(p - 1); }
        if (x < w - 1 && !seen[p + 1] && g[p + 1] <= thr) { seen[p + 1] = 1; stack.push(p + 1); }
        if (y > 0 && !seen[p - w] && g[p - w] <= thr) { seen[p - w] = 1; stack.push(p - w); }
        if (y < h - 1 && !seen[p + w] && g[p + w] <= thr) { seen[p + w] = 1; stack.push(p + w); }
      }
      const bw = x1 - x0 + 1, bh = y1 - y0 + 1;
      // a square rotated up to 45° still fills at least half its bounding box
      if (n < minArea || n > maxArea || bw / bh < 0.6 || bw / bh > 1.6 || n / (bw * bh) < 0.5) continue;
      out.push({ id: out.length, x: sx / n, y: sy / n, size: Math.sqrt(n) });
    }
    return out;
  }

  const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const cross = (o, a, b) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);

  // Pick the four blobs (one per image corner region) that best look like the form's markers.
  // Returns [[x,y] x4] in the order TL, TR, BR, BL of the printed page, or null.
  function findMarkers(g, w, h) {
    const blobs = squareBlobs(g, w, h);
    const corners = [{ x: 0, y: 0 }, { x: w, y: 0 }, { x: w, y: h }, { x: 0, y: h }];
    const near = corners.map(c => [...blobs].sort((a, b) => dist(a, c) - dist(b, c)).slice(0, 4));
    if (near.some(l => !l.length)) return null;
    const expected = SPAN_MM[1] / SPAN_MM[0];
    let best = null;
    for (const a of near[0]) for (const b of near[1]) for (const c of near[2]) for (const d of near[3]) {
      const q = [a, b, c, d];
      if (new Set(q.map(p => p.id)).size < 4) continue;
      const sizes = q.map(p => p.size);
      if (Math.max(...sizes) / Math.min(...sizes) > 1.8) continue;
      // must be a convex quadrilateral going round in order
      const turns = q.map((p, i) => Math.sign(cross(p, q[(i + 1) % 4], q[(i + 2) % 4])));
      if (new Set(turns).size !== 1 || turns[0] === 0) continue;
      const across = dist(a, b) + dist(d, c), down = dist(a, d) + dist(b, c);
      const ratio = Math.max(across, down) / Math.min(across, down);
      if (Math.abs(ratio - expected) > 0.4) continue;
      const area = Math.abs(cross(a, b, c) + cross(a, c, d)) / 2;
      if (area < w * h * 0.15) continue;  // the form should fill a fair part of the photo
      // the real markers are the same size and sit in the form's proportions
      const score = Math.abs(ratio - expected) + 0.5 * (Math.max(...sizes) / Math.min(...sizes) - 1);
      if (!best || score < best.score) best = { q, score, sideways: across > down };
    }
    if (!best) return null;
    // photo taken sideways: rotate the corner order so the page's long side comes out vertical
    const q = best.sideways ? [best.q[3], best.q[0], best.q[1], best.q[2]] : best.q;
    return q.map(p => [p.x, p.y]);
  }

  // Solve A·x = b (8×8) by Gaussian elimination with partial pivoting
  function solve(A, b) {
    const n = b.length, M = A.map((row, i) => [...row, b[i]]);
    for (let c = 0; c < n; c++) {
      let piv = c;
      for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[piv][c])) piv = r;
      [M[c], M[piv]] = [M[piv], M[c]];
      for (let r = 0; r < n; r++) {
        if (r === c) continue;
        const f = M[r][c] / M[c][c];
        for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k];
      }
    }
    return M.map((row, i) => row[n] / row[i]);
  }

  // 3×3 homography (row-major) that maps each dst point to its src point
  function homography(src, dst) {
    const A = [], b = [];
    for (let i = 0; i < 4; i++) {
      const [x, y] = dst[i], [u, v] = src[i];
      A.push([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.push(u);
      A.push([0, 0, 0, x, y, 1, -v * x, -v * y]); b.push(v);
    }
    return [...solve(A, b), 1];
  }

  function project(H, x, y) {
    const z = H[6] * x + H[7] * y + H[8];
    return [(H[0] * x + H[1] * y + H[2]) / z, (H[3] * x + H[4] * y + H[5]) / z];
  }

  // Flatten the page between the marker centres into a straight grayscale image
  function warp(g, w, h, markers) {
    const W = SPAN_MM[0] * PX_PER_MM, H = SPAN_MM[1] * PX_PER_MM, out = new Uint8Array(W * H);
    const M = homography(markers, [[0, 0], [W, 0], [W, H], [0, H]]);
    for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
      const [u, v] = project(M, x + 0.5, y + 0.5);
      const x0 = Math.floor(u - 0.5), y0 = Math.floor(v - 0.5), fx = u - 0.5 - x0, fy = v - 0.5 - y0;
      if (x0 < 0 || y0 < 0 || x0 + 1 >= w || y0 + 1 >= h) { out[y * W + x] = 255; continue; }
      const i = y0 * w + x0;  // bilinear blend of the four nearest pixels
      out[y * W + x] = (g[i] * (1 - fx) + g[i + 1] * fx) * (1 - fy) + (g[i + w] * (1 - fx) + g[i + w + 1] * fx) * fy;
    }
    return { g: out, w: W, h: H };
  }

  // ---- Browser wrapper ----
  function grayFromBitmap(bmp, maxSide) {
    const k = Math.min(1, maxSide / Math.max(bmp.width, bmp.height));
    const w = Math.round(bmp.width * k), h = Math.round(bmp.height * k);
    const ctx = Object.assign(document.createElement('canvas'), { width: w, height: h }).getContext('2d');
    ctx.drawImage(bmp, 0, 0, w, h);
    return { g: toGray(ctx.getImageData(0, 0, w, h).data, w, h), w, h };
  }

  function grayToJpeg({ g, w, h }) {
    const canvas = Object.assign(document.createElement('canvas'), { width: w, height: h });
    const ctx = canvas.getContext('2d'), img = ctx.createImageData(w, h);
    for (let j = 0, i = 0; j < g.length; j++, i += 4) { img.data[i] = img.data[i + 1] = img.data[i + 2] = g[j]; img.data[i + 3] = 255; }
    ctx.putImageData(img, 0, 0);
    return fitJpeg(canvas);
  }

  // nginx refuses request bodies over 1MB by default, so step the quality down until it fits
  function fitJpeg(canvas) {
    let url;
    for (const q of [0.85, 0.75, 0.65, 0.55, 0.45]) if ((url = canvas.toDataURL('image/jpeg', q)).length < 900_000) break;
    return url;
  }

  // Bottle photo -> colour JPEG data URL, kept in colour because labels rely on it
  async function photo(file) {
    const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const k = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const canvas = Object.assign(document.createElement('canvas'), { width: Math.round(bmp.width * k), height: Math.round(bmp.height * k) });
    canvas.getContext('2d').drawImage(bmp, 0, 0, canvas.width, canvas.height);
    return fitJpeg(canvas);
  }

  // File from an <input type=file> -> { dataUrl, straightened }
  async function prepare(file) {
    const bmp = await createImageBitmap(file, { imageOrientation: 'from-image' });
    const small = grayFromBitmap(bmp, 1000), big = grayFromBitmap(bmp, 2400);
    const found = findMarkers(small.g, small.w, small.h);
    if (!found) return { dataUrl: grayToJpeg(grayFromBitmap(bmp, 1600)), straightened: false };
    const k = big.w / small.w;
    return { dataUrl: grayToJpeg(warp(big.g, big.w, big.h, found.map(([x, y]) => [x * k, y * k]))), straightened: true };
  }

  return { toGray, otsu, squareBlobs, findMarkers, homography, project, warp, prepare, photo, SPAN_MM, PX_PER_MM };
})();

if (typeof module !== 'undefined') module.exports = Scan;
