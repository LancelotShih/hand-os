// Position, absolute coil field, matching choices and fitted poles in saved map axes.
const POS_VIEW_START = {yaw: -35, pitch: 25, zoom: 1};
const TRAIL_S = 4;
const COIL_LENGTH_CM = 5, COIL_WIDTH_CM = 4, COIL_HEIGHT_CM = 2;
const COIL_DRAWING_SCALE = 0.5;
const BOARD_HALF_SIZE_CM = 0.6, BOARD_HALF_THICKNESS_CM = 0.08;
const POSITION_GRID_SPACING_CM = 1, POSITION_GRID_LABEL_SPACING_CM = 5;
const posCamera = {...POS_VIEW_START};
const posTrail = [];
let posLatest = null, posState = null, posDrag = null;
let posOrientationQuat = null, positionGridVisible = false, posIsPCB = false;

async function requestPositionChange(path, body = {}, missingRouteMessage) {
  const response = await fetch(path, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  });
  if (response.status === 404) {
    throw new Error(missingRouteMessage || "This control is unavailable. Reload the page and try again.");
  }
  if (!response.headers.get("Content-Type")?.includes("application/json")) {
    throw new Error("The tracker returned an unexpected response. Reload the page and try again.");
  }
  const result = await response.json();
  if (!response.ok || !result.ok) throw new Error(result.error || "The tracker rejected the request.");
}

(function controls() {
  const view = $("posview");
  view.addEventListener("pointerdown", e => { posDrag = [e.clientX, e.clientY]; view.setPointerCapture(e.pointerId); });
  view.addEventListener("pointermove", e => {
    if (!posDrag) return;
    posCamera.yaw += (e.clientX - posDrag[0]) * 0.5;
    posCamera.pitch = Math.max(-89, Math.min(89, posCamera.pitch + (e.clientY - posDrag[1]) * 0.5));
    posDrag = [e.clientX, e.clientY];
  });
  view.addEventListener("pointerup", () => { posDrag = null; });
  view.addEventListener("pointercancel", () => { posDrag = null; });
  view.addEventListener("wheel", e => {
    e.preventDefault();
    posCamera.zoom = Math.max(0.4, Math.min(6, posCamera.zoom * Math.exp(-e.deltaY * 0.001)));
  }, {passive: false});
  const reset = () => Object.assign(posCamera, POS_VIEW_START);
  view.addEventListener("dblclick", reset);
  $("posreset").onclick = reset;
  const grid = $("posgridtoggle");
  grid.onchange = () => { positionGridVisible = grid.checked; };

  const send = (path, body) => requestPositionChange(path, body)
    .catch(error => { $("calstatus").textContent = error.message; });
  const xyz = (ids, path) => {
    const v = ids.map(id => parseFloat($(id).value));
    if (v.some(isNaN)) { $("calstatus").textContent = "Enter all three sensor coordinates, x, y and z, in centimeters from the coil center."; return; }
    send(path, {x: v[0], y: v[1], z: v[2]});
  };
  $("calcapture").onclick = () => xyz(["calx", "caly", "calz"], "/locate/point");
  $("flippolarity").onclick = () => send("/locate/preview/flip");
  $("calcancel").onclick = () => send("/locate/cancel");
  $("calclear").onclick = () => {
    if (confirm("Delete all recorded coil-calibration measurements and the fitted coil model? Sensor corrections and saved map axes will be kept.")) send("/locate/clear");
  };
  const editForm = $("caledit"), editSave = $("caleditsave"), editError = $("calediterror");
  const editInputs = [$("caleditx"), $("caledity"), $("caleditz")];
  const editRestartHint = "Restart the tracker and reload the page to enable coordinate editing.";
  let editing = null;
  const closeEdit = () => {
    editForm.hidden = true;
    editing = null;
  };
  $("caleditcancel").onclick = closeEdit;
  editForm.onsubmit = async e => {
    e.preventDefault();
    if (!editing || editSave.disabled) return;
    if (!editing.points_revision) {
      editError.textContent = editRestartHint;
      return;
    }
    const [x, y, z] = editInputs.map(input => input.valueAsNumber);
    if (![x, y, z].every(Number.isFinite)) {
      editError.textContent = "Enter all three coordinates.";
      return;
    }
    const selection = editing;
    editSave.disabled = true;
    editError.textContent = "";
    try {
      await requestPositionChange("/locate/edit", {...selection, x, y, z}, editRestartHint);
      if (editing === selection) closeEdit();
    } catch (error) {
      if (editing === selection) editError.textContent = error.message;
    } finally {
      editSave.disabled = false;
    }
  };
  $("calrows").addEventListener("click", e => {
    const {remove, edit} = e.target.dataset;
    if (remove !== undefined) send("/locate/remove", {index: Number(remove)});
    if (edit === undefined || editSave.disabled) return;
    const index = Number(edit), point = posState?.points[index];
    if (!point || posState.capturing) return;
    editing = {index, points_revision: posState.points_revision};
    $("caledittitle").textContent = "Edit point " + (index + 1);
    editInputs.forEach((input, axis) => { input.value = point.position[axis]; });
    editError.textContent = editing.points_revision ? "" : editRestartHint;
    editForm.hidden = false;
    editInputs[0].focus();
  });
})();

function showPositionChoices(candidates) {
  const box = $("positionchoices");
  while (box.children.length > candidates.length) box.lastChild.remove();
  candidates.forEach((p, i) => {
    let button = box.children[i];
    if (!button) {
      button = document.createElement("button"); box.appendChild(button);
      button.onclick = async () => {
        const q = JSON.parse(button.dataset.position);
        if (await post("/locate/choose", {x: q[0], y: q[1], z: q[2], reference_id: button.dataset.reference})) {
          posTrail.length = 0;
        }
      };
    }
    const verb = posLatest?.locate?.position ? "Switch to" : "Choose";
    button.textContent = verb + " (" + displayVector(p).map(v => v.toFixed(1)).join(", ") + ") cm";
    button.dataset.position = JSON.stringify(p);
    button.dataset.reference = posState && posState.reference_id;
  });
}

function positionSample(sample) {
  posLatest = sample;
  const loc = sample && sample.locate, now = performance.now() / 1000;
  const badge = $("positionambiguity");
  const ambiguityText = $("positionambiguitytext");
  const possible = loc && (loc.alternatives || loc.candidates) || [];
  badge.hidden = !(loc && loc.ambiguous);
  const count = possible.length + Number(!!loc?.position);
  const description = loc?.ambiguous ? "Ambiguous position (" + count + " matches)" : "";
  if (ambiguityText.textContent !== description) ambiguityText.textContent = description;
  badge.title = (loc && (loc.warning || loc.why) || "")
    + " Red question marks show other sampled matching positions; the set may not be exhaustive.";
  if (loc && loc.position) posTrail.push({t: now, p: loc.position});
  while (posTrail.length && posTrail[0].t < now - TRAIL_S) posTrail.shift();
  const b = measuredCoilField(sample);
  $("poscoilfield").textContent = b ? Math.hypot(...b).toFixed(1) + " uT" : "-";
  $("historywarning").hidden = !(loc && loc.history_based);
  $("historywarning").textContent = loc && loc.warning || "";
  if (!loc || !loc.position) {
    $("posxyz").textContent = loc ? loc.why : "Waiting for a coil-off ambient measurement.";
    ["posfromcoil", "posprec"].forEach(id => { $(id).textContent = "-"; });
    $("posprec").className = "";
    return;
  }
  $("posxyz").textContent = displayVector(loc.position).map((v, k) => "xyz"[k] + " " + v.toFixed(1)).join("  ") + " cm (displayed axes)";
  $("posfromcoil").textContent = loc.from_coil_cm.toFixed(1) + " cm";
  $("posprec").textContent = loc.mm_per_ut >= 999 ? "999 mm per uT or more" : loc.mm_per_ut.toFixed(1) + " mm per uT";
  $("posprec").className = loc.mm_per_ut > 4 ? "bad" : "";
}

function positionState(state) {
  const s = state.locate;
  posOrientationQuat = state.orientation_quat;
  posIsPCB = state.sensor_name === "MMC5983MA";
  if (!s || !state.coil_on || !posState || posState.frame_id !== s.frame_id
      || posState.reference_id !== s.reference_id || posState.preview_polarity !== s.preview_polarity) {
    posLatest = null; posTrail.length = 0; $("historywarning").hidden = true;
  }
  posState = s;
  $("poscard").style.display = s ? "block" : "none";
  if (!s) return;
  const preview = s.preview_polarity != null;
  $("positionpreview").hidden = !preview;
  const n = s.points.length, distinct = s.distinct_points ?? n;
  $("calcapture").disabled = s.capturing || !state.ambient_ready || !state.coil_on || s.legacy_calibration;
  $("calcancel").style.display = s.capturing ? "" : "none";
  $("calclear").disabled = (!n && !s.legacy_calibration) || s.capturing;
  $("calstatus").textContent = s.message || (s.capturing ? "Recording the field. Hold still: " + Math.round(s.capture_done * 100) + "%"
    : s.fitting ? "Fitting the coil model and building the field lookup table..."
    : distinct < s.min_points ? distinct + " distinct positions recorded; at least " + s.min_points + " are needed. Use different positions and heights." : "");
  const c = s.coil;
  $("coilsummary").textContent = preview
    ? "Preview assumes a 5 cm coil along X. Start beyond the +X end. Recorded measurements replace the preview after the fit."
    : c ? "Fitted coil center is " + c.center_off_cm.toFixed(1) + " cm from the entered origin. "
    + s.lookup_points + " model-generated lookup entries. North is red; south is blue."
    : "No fitted coil model is ready. Record fields at measured positions after the coil-off startup step.";
  showPositionChoices(state.coil_on ? s.candidates || [] : []);
  const key = JSON.stringify([s.points.map(pt => pt.position), s.capturing]), rows = $("calrows");
  if (rows.dataset.key === key) return;
  rows.dataset.key = key; rows.textContent = "";
  s.points.forEach((pt, i) => {
    const row = document.createElement("tr");
    [i + 1, ...pt.position.map(v => v.toFixed(1))].forEach(text => {
      const cell = document.createElement("td"); cell.textContent = text; row.appendChild(cell);
    });
    const cell = document.createElement("td");
    cell.className = "point-actions";
    const edit = document.createElement("button"), del = document.createElement("button");
    edit.textContent = "Edit"; edit.dataset.edit = i; edit.disabled = s.capturing;
    edit.setAttribute("aria-label", "Edit coordinates for measurement " + (i + 1));
    del.textContent = "Remove"; del.dataset.remove = i;
    del.setAttribute("aria-label", "Remove coil-calibration measurement " + (i + 1));
    cell.append(edit, del); row.appendChild(cell); rows.appendChild(row);
  });
}

function drawPosition() {
  const canvas = $("posview");
  if (!posState || canvas.offsetParent === null) return;
  const [g, w, h] = fit(canvas);
  const coil = posState.coil, range = posState.range_cm;
  const mid = [0, 0, 0];                               // the coil's center
  const u = Math.min(w, h) / (range * 3.4) * posCamera.zoom;
  const projectDisplayed = p => {
    const c = cam(p, posCamera);
    return [w / 2 + c[0] * u, h / 2 - c[1] * u, c[2]];
  };
  const px = p => projectDisplayed(displayVector(p));
  const line = (a, b, col, wd, dash) => {
    g.strokeStyle = col; g.lineWidth = wd; g.setLineDash(dash || []);
    g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke(); g.setLineDash([]);
  };
  const label = (p, text, col) => { g.fillStyle = col; g.font = "12px system-ui"; g.fillText(text, p[0] + 5, p[1] - 5); };

  // the working cube around the coil
  const r = range, corners = [];
  for (const x of [-r, r]) for (const y of [-r, r]) for (const z of [-r, r]) corners.push([mid[0] + x, mid[1] + y, mid[2] + z]);
  [[0,1],[2,3],[4,5],[6,7],[0,2],[1,3],[4,6],[5,7],[0,4],[1,5],[2,6],[3,7]]
    .forEach(([a, b]) => line(px(corners[a]), px(corners[b]), css("--line"), 1));

  if (positionGridVisible) drawPositionGrid(g, projectDisplayed, r, line, label);

  if (coil) {
    drawField(g, px, coil, mid, range);
    drawCoil(g, px, coil);
  }

  // 0, the coil's center, and the axes
  const zero = px(mid);
  displayBasis().forEach((axis, k) => {
    const e = px(axis.map(v => v * 6));
    line(zero, e, css("--dim"), 1.5); label(e, "+" + "XYZ"[k], css("--dim"));
  });
  g.fillStyle = css("--dim"); g.beginPath(); g.arc(zero[0], zero[1], 3, 0, 7); g.fill();
  label(zero, "coil center (0)", css("--dim"));

  posState.points.forEach((pt, i) => {
    const q = px(pt.position);
    g.strokeStyle = css("--pred"); g.lineWidth = 1.5;
    g.beginPath(); g.arc(q[0], q[1], 4, 0, 7); g.stroke();
    label(q, String(i + 1), css("--pred"));
  });

  for (let i = 1; i < posTrail.length; i++) {
    g.globalAlpha = i / posTrail.length;
    line(px(posTrail[i - 1].p), px(posTrail[i].p), css("--trace"), 2);
  }
  g.globalAlpha = 1;

  const loc = posLatest && posLatest.locate;
  if (loc && loc.ambiguous) {
    drawAlternativePositions(g, px, loc.position ? loc.alternatives : loc.candidates);
  }
  if (loc && loc.position) {
    const p = loc.position;
    const [x, y] = displayVector(p);
    line(px(p), projectDisplayed([x, y, 0]), css("--dim"), 1, [3, 3]);
    const q = posOrientationQuat || posLatest.quat || [1, 0, 0, 0];
    if (posIsPCB) {
      drawPCB(g, px, p, q, 1.8, BOARD_HALF_THICKNESS_CM);
    } else {
      drawBoard(g, px, p, q);
    }
    const b = measuredCoilField(posLatest, coil);    // what the ICM reads from the coil
    if (b) {
      const size = Math.hypot(...b), len = fieldLength(size, 6);
      const tip = px(p.map((v, k) => v + b[k] / size * len));
      fieldArrow(g, px(p), tip, css("--meas"), 3, 10);
      label(tip, size.toFixed(0) + " µT", css("--meas"));
    }
  }
}

function drawAlternativePositions(g, px, positions) {
  for (const p of positions || []) {
    const point = px(p);
    g.globalAlpha = 0.65;
    g.strokeStyle = css("--bad"); g.lineWidth = 1.5; g.setLineDash([3, 3]);
    g.beginPath(); g.arc(point[0], point[1], 7, 0, 7); g.stroke();
    g.setLineDash([]);
    g.fillStyle = css("--bad"); g.font = "bold 10px system-ui"; g.fillText("?", point[0] - 3, point[1] + 4);
  }
  g.globalAlpha = 1;
}

function drawPositionGrid(g, px, range, line, label) {
  const limit = Math.floor(range / POSITION_GRID_SPACING_CM) * POSITION_GRID_SPACING_CM;
  for (let v = -limit; v <= limit; v += POSITION_GRID_SPACING_CM) {
    const major = v % POSITION_GRID_LABEL_SPACING_CM === 0;
    g.globalAlpha = v === 0 ? 0.9 : major ? 0.75 : 0.55;
    const color = major ? css("--dim") : css("--line");
    const width = v === 0 ? 1.5 : major ? 1.2 : 0.8;
    line(px([v, -limit, 0]), px([v, limit, 0]), color, width);
    line(px([-limit, v, 0]), px([limit, v, 0]), color, width);
  }
  g.globalAlpha = 0.8;
  for (let v = -limit; v <= limit; v += POSITION_GRID_LABEL_SPACING_CM) {
    label(px([v, -limit, 0]), String(v), css("--dim"));
    if (v !== -limit) label(px([-limit, v, 0]), String(v), css("--dim"));
  }
  label(px([limit, 0, 0]), "x (cm)", css("--dim"));
  label(px([0, limit, 0]), "y (cm)", css("--dim"));
  g.globalAlpha = 1;
}

function drawCoil(g, px, coil) {
  const a = coil.axis;
  let side = [a[1], -a[0], 0];
  if (Math.hypot(...side) < 0.1) side = [1, 0, 0];
  side = side.map(v => v / Math.hypot(...side));
  const up = [a[1]*side[2]-a[2]*side[1], a[2]*side[0]-a[0]*side[2], a[0]*side[1]-a[1]*side[0]];
  const ends = [[1, "North", "#dc5454", -12], [-1, "South", "#4a88e4", 18]];
  const halfLength = COIL_LENGTH_CM * COIL_DRAWING_SCALE / 2;
  ends.forEach(([sign, name, color, labelOffset]) => {
    const center = a.map(v => sign * v * halfLength / 2);
    drawBox(g, px, center, [a, side, up], [
      halfLength / 2,
      COIL_WIDTH_CM * COIL_DRAWING_SCALE / 2,
      COIL_HEIGHT_CM * COIL_DRAWING_SCALE / 2
    ], color);
    const tip = px(a.map(v => sign * v * halfLength));
    g.fillStyle = color; g.beginPath(); g.arc(tip[0], tip[1], 2, 0, 7); g.fill();
    g.font = "bold 11px system-ui"; g.fillText(name, tip[0] + 5, tip[1] + labelOffset / 2);
  });
}

function drawBoard(g, px, p, q) {
  const axes = [[1, 0, 0], [0, 1, 0], [0, 0, 1]].map(e => rot(q || [1, 0, 0, 0], e));
  drawBox(g, px, p, axes, [BOARD_HALF_SIZE_CM, BOARD_HALF_SIZE_CM, BOARD_HALF_THICKNESS_CM], css("--board"));
  const nose = px([0, 1, 2].map(k => p[k] + axes[0][k] * BOARD_HALF_SIZE_CM + axes[2][k] * BOARD_HALF_THICKNESS_CM));
  g.fillStyle = css("--ink"); g.beginPath(); g.arc(nose[0], nose[1], 3, 0, 7); g.fill();
}
