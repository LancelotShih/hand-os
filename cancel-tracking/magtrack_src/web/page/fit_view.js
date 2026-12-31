// Orthographic view in the magnetometer's own axes.
function fitWireframe(center, radii) {
  const rings = [];
  const point = (latitude, longitude) => [
    center[0] + radii[0] * Math.cos(latitude) * Math.cos(longitude),
    center[1] + radii[1] * Math.cos(latitude) * Math.sin(longitude),
    center[2] + radii[2] * Math.sin(latitude),
  ];
  for (let i = -2; i <= 2; i++) {
    rings.push(Array.from({length: 73}, (_, j) => point(i * Math.PI / 6, j * Math.PI / 36)));
  }
  for (let i = 0; i < 8; i++) {
    rings.push(Array.from({length: 37}, (_, j) => point(-Math.PI / 2 + j * Math.PI / 36, i * Math.PI / 4)));
  }
  return rings;
}

function drawFitShell(g, project, center, radii, color, dashed) {
  const [cx, cy] = project(center);
  // Project the three principal radii. The eigenvalues of their 2D
  // covariance give the squared semiaxes of the ellipsoid's silhouette.
  let xx = 0, xy = 0, yy = 0;
  radii.forEach((radius, axis) => {
    const [x, y] = project(center.map((v, i) => v + (i === axis ? radius : 0)));
    xx += (x - cx) ** 2;
    xy += (x - cx) * (y - cy);
    yy += (y - cy) ** 2;
  });
  const spread = Math.hypot(xx - yy, 2 * xy);
  const major = Math.sqrt((xx + yy + spread) / 2);
  const minor = Math.sqrt(Math.max(0, (xx + yy - spread) / 2));
  const angle = Math.atan2(2 * xy, xx - yy) / 2;

  g.save();
  g.translate(cx, cy);
  g.rotate(angle);
  g.scale(major, minor);
  const light = g.createRadialGradient(-0.32, -0.38, 0, 0, 0, 1);
  light.addColorStop(0, color + "88");
  light.addColorStop(0.65, color + "44");
  light.addColorStop(1, color + "15");
  g.fillStyle = light;
  g.beginPath();
  g.arc(0, 0, 1, 0, 2 * Math.PI);
  g.fill();
  g.restore();

  g.beginPath();
  g.ellipse(cx, cy, major, minor, angle, 0, 2 * Math.PI);
  g.strokeStyle = color;
  g.globalAlpha = 0.9;
  g.lineWidth = 2;
  if (dashed) g.setLineDash([5, 4]);
  g.stroke();
  g.setLineDash([]);
  g.lineWidth = 1;
  g.globalAlpha = 1;
}

function showFitAttempt(container, status, {points, result}) {
  const zero = [0, 0, 0];
  const raw = {points, center: result?.center, radii: result?.radii, color: "--meas"};
  const corrected = result && {
    points: points.map(p => p.map((v, i) => (v - result.center[i]) * result.gains[i])),
    color: "--action",
    center: zero,
    radii: zero.map(() => result.field_ut),
  };
  let extent = 1;
  for (const view of [raw, corrected].filter(Boolean)) {
    for (const p of view.points) extent = Math.max(extent, Math.hypot(...p));
    if (view.radii) extent = Math.max(extent, Math.hypot(...view.center) + Math.max(...view.radii));
    view.rings = view.radii ? fitWireframe(view.center, view.radii) : [];
  }
  extent = Math.ceil(extent / 5) * 5;

  const controls = document.createElement("div");
  controls.className = "fitcontrols";
  const label = document.createElement("label");
  label.textContent = "Show ";
  const select = document.createElement("select");
  for (const [value, name] of [["overlay", "Raw + corrected"], ["raw", "Raw only"], ["corrected", "Corrected only"]]) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = name;
    select.append(option);
  }
  label.append(select);
  if (result) controls.append(label);
  const reset = document.createElement("button");
  reset.type = "button";
  reset.textContent = "Reset view";
  controls.append(reset);
  const hint = document.createElement("p");
  hint.className = "hint";
  hint.textContent = "Drag or use arrow keys to rotate. The axes cross at zero.";
  const legend = document.createElement("div");
  legend.className = "fitlegend";
  const rawKey = document.createElement("span");
  rawKey.className = "fitkey-raw";
  rawKey.textContent = result ? "Raw · solid shell" : "Raw readings";
  legend.append(rawKey);
  if (result) {
    const correctedKey = document.createElement("span");
    correctedKey.className = "fitkey-corrected";
    correctedKey.textContent = "Corrected · dashed shell";
    legend.append(correctedKey);
  }

  const canvas = document.createElement("canvas");
  canvas.className = "fitcanvas";
  canvas.tabIndex = 0;
  canvas.setAttribute("aria-label", "3D magnetometer readings. Use arrow keys to rotate.");
  container.append(controls, hint, legend, canvas);

  let yaw = 0.65, pitch = 0.45, dragging = null;
  function draw() {
    const [g, w, h] = fit(canvas);
    if (!w || !h) return;
    const views = !corrected || select.value === "raw" ? [raw]
      : select.value === "corrected" ? [corrected] : [raw, corrected];
    const scale = Math.min(w, h) * 0.40 / extent;
    const cy = Math.cos(yaw), sy = Math.sin(yaw);
    const cp = Math.cos(pitch), sp = Math.sin(pitch);
    const project = ([x, y, z]) => {
      const horizontal = x * cy - y * sy;
      const depth = x * sy + y * cy;
      return [w / 2 + scale * horizontal, h / 2 - scale * (z * cp - depth * sp), depth * cp + z * sp];
    };
    const origin = project(zero);
    g.strokeStyle = css("--dim");
    g.fillStyle = css("--ink");
    g.font = "12px sans-serif";
    for (let i = 0; i < 3; i++) {
      const end = project(zero.map((_, k) => k === i ? extent : 0));
      g.beginPath();
      g.moveTo(...origin.slice(0, 2));
      g.lineTo(...end.slice(0, 2));
      g.stroke();
      g.fillText("XYZ"[i], end[0] + 4, end[1] - 4);
    }

    for (const view of views) {
      if (!view.radii) continue;
      const color = css(view.color);
      drawFitShell(g, project, view.center, view.radii, color, view === corrected);
      g.strokeStyle = color;
      g.globalAlpha = 0.24;
      g.beginPath();
      for (const ring of view.rings) {
        ring.forEach((point, i) => {
          const [x, y] = project(point);
          if (i === 0) g.moveTo(x, y);
          else g.lineTo(x, y);
        });
      }
      g.stroke();
      g.globalAlpha = 1;
    }

    for (const view of views) {
      const center = project(view.center || zero);
      g.fillStyle = css(view.color);
      for (const point of view.points) {
        const [x, y, depth] = project(point);
        g.globalAlpha = depth > center[2] ? 0.72 : 0.24;
        g.fillRect(x - 1, y - 1, 2, 2);
      }
      g.globalAlpha = 1;
      if (view.radii) g.fillRect(center[0] - 2.5, center[1] - 2.5, 5, 5);
    }

    const description = points.length + " readings · " + extent + " µT from zero to each axis tip. "
      + (views.includes(corrected) ? "95% corrected strength variation: " + result.spread_after_ut.toFixed(1) + " µT."
        : result ? "Raw readings and fitted ellipsoid." : "This attempt did not produce a fit.");
    if (status.textContent !== description) status.textContent = description;
  }

  function rotate(dx, dy) {
    yaw += dx;
    pitch = Math.max(-Math.PI / 2, Math.min(Math.PI / 2, pitch + dy));
    draw();
  }
  canvas.onpointerdown = e => {
    if (dragging || e.button !== 0) return;
    dragging = {id: e.pointerId, x: e.clientX, y: e.clientY};
    canvas.setPointerCapture(e.pointerId);
  };
  canvas.onpointermove = e => {
    if (dragging?.id !== e.pointerId) return;
    rotate((e.clientX - dragging.x) * 0.01, (e.clientY - dragging.y) * 0.01);
    dragging.x = e.clientX;
    dragging.y = e.clientY;
  };
  canvas.onlostpointercapture = e => {
    if (dragging?.id === e.pointerId) dragging = null;
  };
  canvas.onkeydown = e => {
    const delta = {ArrowLeft: [-0.1, 0], ArrowRight: [0.1, 0], ArrowUp: [0, -0.1], ArrowDown: [0, 0.1]}[e.key];
    if (!Array.isArray(delta)) return;
    e.preventDefault();
    rotate(...delta);
  };
  select.onchange = draw;
  reset.onclick = () => { yaw = 0.65; pitch = 0.45; draw(); };
  const observer = new ResizeObserver(draw);
  observer.observe(canvas);
  return () => observer.disconnect();
}

for (const side of SIDES) {
  const button = side.part("loadfit"), status = side.part("fitstatus"), plots = side.part("fitplots");
  let dispose;
  button.onclick = async () => {
    button.disabled = true;
    status.textContent = "Loading saved tumble…";
    dispose?.();
    plots.replaceChildren();
    try {
      const response = await fetch("/tumble/" + side.key, {cache: "no-store"});
      if (!response.ok) throw new Error("Could not load the last tumble.");
      const {attempt, error} = await response.json();
      if (error) throw new Error(error);
      if (attempt) dispose = showFitAttempt(plots, status, attempt);
      else status.textContent = "Finish a tumble to see its readings here.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  };
}
