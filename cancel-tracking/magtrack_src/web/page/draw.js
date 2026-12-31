// Small helpers shared by the page's scripts.
const $ = id => document.getElementById(id);
const part = name => $("sensorpanel").querySelector("." + name);
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();

function fit(c) {
  const r = c.getBoundingClientRect(), s = devicePixelRatio || 1;
  if (c.width !== Math.round(r.width * s) || c.height !== Math.round(r.height * s)) {
    c.width = Math.round(r.width * s); c.height = Math.round(r.height * s);
  }
  const g = c.getContext("2d");
  g.setTransform(s, 0, 0, s, 0, 0);
  g.clearRect(0, 0, r.width, r.height);
  return [g, r.width, r.height];
}

function drawBox(g, px, center, axes, half, color) {
  const v = [];
  for (const a of [-1, 1]) for (const b of [-1, 1]) for (const c of [-1, 1]) {
    v.push(px([0, 1, 2].map(k => center[k] + a*half[0]*axes[0][k] + b*half[1]*axes[1][k] + c*half[2]*axes[2][k])));
  }
  const faces = [[0,1,3,2,.75],[4,5,7,6,.75],[0,1,5,4,.6],[2,3,7,6,.6],[0,2,6,4,.9],[1,3,7,5,.9]]
    .map(f => ({f, z: f.slice(0, 4).reduce((s, i) => s + v[i][2], 0) / 4}))
    .sort((a, b) => b.z - a.z);
  g.strokeStyle = css("--card"); g.lineWidth = 1;
  for (const {f} of faces) {
    g.globalAlpha = f[4]; g.fillStyle = color;
    g.beginPath(); f.slice(0, 4).forEach((i, k) => k ? g.lineTo(v[i][0], v[i][1]) : g.moveTo(v[i][0], v[i][1]));
    g.closePath(); g.fill(); g.globalAlpha = 1; g.stroke();
  }
  return v;
}
