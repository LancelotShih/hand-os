// Live data, primary magnetometer readouts, and browser controls.
let latest = null, state = null, orientationQuat = null;
let recordingRequestError = null;
const HIST_S = 20;
const tumbleTrail = [];

async function post(path, body = {}) {
  try {
    const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || "Request failed");
    $("requeststatus").textContent = ""; return true;
  } catch (error) { $("requeststatus").textContent = error.message; return false; }
}
$("capture").onclick = () => {
  if (confirm("Switch the electromagnet OFF and hold still. Is the coil off now?")) post("/ambient/capture", {coil_off: true});
};
$("coilon").onclick = () => {
  const on = !(state && state.coil_on);
  const prompt = on
    ? "Switch the electromagnet ON manually, then confirm to start tracking."
    : "Switch the electromagnet OFF manually, then confirm to pause tracking.";
  if (confirm(prompt)) post("/coil/power", {on});
};
$("mapjumpto").onclick = () => $("mappingheading").focus();
$("setaxes").onclick = () => {
  const hasMap = Boolean(state?.locate?.frame_id || state?.locate?.points?.length);
  let prompt = "Switch the coil OFF, align IMU +X and +Y with your grid, and hold the board still.";
  if (hasMap) prompt += " A successful capture will replace the saved axes and clear its map points.";
  if (confirm(prompt)) post("/map/axes/capture", {coil_off: true, replace_map: hasMap});
};
$("dismissreconnect").onclick = () => post("/warnings/reconnect/dismiss");
$("tumble").onclick = () => post("/tumble/start");
$("tumblefinish").onclick = () => post("/tumble/finish");
$("tumblecancel").onclick = () => post("/tumble/cancel");
$("reset").onclick = () => {
  if (confirm("Clear the magnetometer's midpoint and scale corrections and the gyroscope zero-rate estimate? Recordings and MMC mounting are kept. Tracking will require new sensor calibration and a new map.")) {
    post("/calibration/reset");
  }
};
part("usecal").onchange = () => post("/calibration/toggle");
$("log").onclick = async () => {
  const button = $("log");
  button.disabled = true;
  try {
    const response = await fetch(state && state.log.active ? "/log/stop" : "/log/start", {method:"POST"});
    const result = await response.json();
    if (!response.ok || !result.ok) throw new Error(result.error || "The server rejected the recording request.");
    recordingRequestError = null;
  } catch (error) {
    recordingRequestError = "Recording request failed: " + error.message;
  } finally {
    button.disabled = false;
    if (state) showLog(state.log);
    else $("logstat").textContent = recordingRequestError || "";
  }
};

function showSample(s) {
  const put = (name, text) => { part(name).textContent = text; };
  const big = part("big"), verdict = part("verdict");
  big.className = "big";
  verdict.className = "verdict";
  put("mm", s ? s.measured_mag.toFixed(1) + " µT" : "–");
  if (!s || s.error_ut === null) {
    big.textContent = "–";
    verdict.textContent = s ? "Waiting for sensor corrections or a coil-off ambient measurement." : "Waiting for sensor readings.";
    ["deg", "peakdeg", "peak", "ambientstrength"].forEach(name => put(name, "–"));
    return;
  }
  big.textContent = s.error_ut.toFixed(1) + " µT";
  put("deg", s.error_deg.toFixed(1) + "°");
  put("peakdeg", s.peak_deg.toFixed(1) + "°");
  put("peak", s.peak.toFixed(1) + " µT");
  put("ambientstrength", s.saved_coil_off_ambient_field_magnitude_ut.toFixed(1) + " µT");
  const lim = state ? state.pass_ut : 5, min = state ? state.pass_min_turn : 30;
  const ok = s.error_ut < lim, mark = ok ? " good" : " bad";
  big.className += mark;
  verdict.className += mark;
  verdict.textContent = !ok ? "Field difference is at or above the " + lim + " µT comparison threshold."
    : s.turn < min ? "Field difference is below " + lim + " µT. For a coil-off check, rotate the board at least " + min + "° from the reference orientation."
    : "Field difference is below the " + lim + " µT comparison threshold.";
}

function sensorStatus(s) {
  if (!s.connected) return "Not connected" + (s.error ? ": " + s.error : "");
  if (s.capturing === "coil_off_ambient") return "Measuring the coil-off ambient field. Hold the board still.";
  if (s.message) return s.message;
  if (!s.mounted) return "Sensor mounting alignment is unknown. Click Calibrate magnetometer and rotate the board. Repeat after remounting the sensor.";
  if (!s.calibration_on) return "Magnetometer midpoint and scale corrections are disabled. Mounting alignment and hardware correction remain in use.";
  return s.have_offset ? "" : "Magnetometer corrections are unavailable. Click Calibrate magnetometer.";
}

function showSensorState(s) {
  const put = (name, text) => { part(name).textContent = text; };
  put("sensorname", s.sensor_name);
  put("status", sensorStatus(s));
  put("rate", s && s.connected ? s.rate_hz.toFixed(0) + " readings a second" : "");
  put("ratenum", s ? s.rate_hz.toFixed(0) : "–");
  put("age", !s || s.ref_age_s === null ? "–" : s.ref_age_s.toFixed(0) + " s");
  // shown before the correction, so it matches the tumble table
  put("off", s && s.calibration_on && s.offset ? s.offset.map((v, i) => (v / s.gains[i]).toFixed(1)).join(", ") : "–");
  const usecal = part("usecal");
  usecal.disabled = !s || s.tumbling;
  if (s && usecal.checked !== s.calibration_on) {
    usecal.checked = s.calibration_on;
    fieldHistory.length = 0;               // the old error was measured the other way
  }
  const r = s && s.tumble_result;
  put("tilt", r ? r.mounting.tilt_deg.toFixed(1) + "°" : "–");
  showTumble(s);
  showResult(r, s && s.calibration_on);
}

function showTumble(s) {
  part("tumble").style.display = s && s.tumbling ? "block" : "none";
  if (!s || !s.tumbling) { tumbleTrail.length = 0; return; }
  const motion = part("tumblemotion");
  motion.hidden = !s.tumble_motion_rejected && !s.tumble_rejected_points;
  const motionText = s.tumble_motion_rejected
    ? "Slow down. Readings are paused during fast turns."
    : s.tumble_rejected_points + " readings skipped during fast turns.";
  if (motion.textContent !== motionText) motion.textContent = motionText;
  const need = state.tumble_min_coverage, bar = part("tumblebar");
  bar.style.width = Math.min(100, s.tumble_coverage / need * 100) + "%";
  bar.className = "tumblebar" + (s.tumble_ready ? " ok" : "");
  const swept = s.tumble_swept.length, total = 26, needed = Math.ceil(need * total);
  part("tumbleinfo").textContent = s.tumble_counting
    ? "Field directions covered: " + swept + " of " + total + ". At least " + needed + " are required, along with enough magnetic readings. Readings collected: " + s.tumble_points + "."
    : "Keep rotating the board, including turning it upside down. Half of the observed reading range: x " + s.tumble_swing[0].toFixed(0) + ", y "
      + s.tumble_swing[1].toFixed(0) + ", z " + s.tumble_swing[2].toFixed(0)
      + " µT. Field-direction counting starts once all three ranges are sufficiently wide and balanced.";
}

function showResult(r, applied) {
  const rows = part("resultrows");
  part("result").style.display = r ? "block" : "none";
  if (!r || rows.dataset.points === String(r.points) + r.field_ut + applied) return;
  rows.dataset.points = String(r.points) + r.field_ut + applied;
  const verdict = part("resultverdict");
  verdict.className = "resultverdict " + (r.passed ? "good" : "bad");
  verdict.textContent = (r.passed ? "Field-strength consistency is within the target: " : "Field-strength consistency is above the target: ")
    + r.spread_after_ut.toFixed(1) + " µT variation for 95% of calibration readings (target " + r.limit_ut + " µT).";
  part("resultnote").textContent = "Before correction, the largest and smallest fitted half-ranges differed by " + r.asymmetry_ut.toFixed(1)
    + " µT. The 95% field-strength variation changed from " + r.spread_before_ut.toFixed(1) + " to "
    + r.spread_after_ut.toFixed(1) + " µT. Fitted field strength: " + r.field_ut.toFixed(1) + " µT."
    + (applied ? " These midpoint and scale corrections are enabled." : " These corrections are saved but disabled by the software-correction switch.");
  rows.textContent = "";
  ["X", "Y", "Z"].forEach((axis, i) => {
    const row = document.createElement("tr");
    const low = r.center[i] - r.radii[i], high = r.center[i] + r.radii[i];
    [axis, low.toFixed(1), high.toFixed(1), r.center[i].toFixed(1), r.radii[i].toFixed(1),
     r.gains[i].toFixed(3)].forEach(text => {
      const cell = document.createElement("td");
      cell.textContent = text;
      row.appendChild(cell);
    });
    rows.appendChild(row);
  });
}

function showSetup(s) {
  const measuring = s.capturing === "coil_off_ambient";
  const saved = s.locate?.frame_id;
  const date = new Date(s.locate?.axes_set_at ?? NaN);
  $("axesdate").textContent = !saved ? "Global axes haven’t been set."
    : Number.isNaN(date.getTime()) ? "Global axes set · date unavailable"
    : "Global axes set " + date.toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
  $("axesinstructions").textContent = measuring ? "Hold still with the coil off."
    : !saved || s.map_needs_rebuild ? "Align IMU +X and +Y with your grid. Keep the coil off."
    : "Use the saved axes in any board orientation. Keep the coil off.";
  const current = !s.ambient_ready ? "ambientstep" : !s.coil_on ? "trackingstep" : "mappingstep";
  for (const id of ["ambientstep", "trackingstep", "mappingstep"]) {
    const step = $(id);
    if (id === current) step.setAttribute("aria-current", "step");
    else step.removeAttribute("aria-current");
  }
  $("capture").hidden = !saved;
  $("capture").disabled = measuring || s.tumbling || s.coil_on || s.map_needs_rebuild;
  $("capture").classList.toggle("primary", current === "ambientstep" && !!saved && !s.map_needs_rebuild);
  $("setaxes").disabled = measuring || s.tumbling || s.coil_on;
  $("setaxes").classList.toggle("primary", !saved || s.map_needs_rebuild);
  $("coilon").disabled = !s.ambient_ready || measuring || s.tumbling || s.frame_id !== saved;
  $("coilon").textContent = s.coil_on ? "Pause tracking" : "Start tracking";
  $("coilon").classList.toggle("primary", current === "trackingstep");
  $("mapjumpto").disabled = !s.locate;
  $("mapjumpto").classList.toggle("primary", current === "mappingstep");
  $("mapblock").hidden = !(s.map_needs_rebuild && !measuring);
}

function showShared() {
  const s = state, l = latest;
  $("tumble").disabled = s.tumbling;
  $("tumblecard").style.display = s.tumbling ? "block" : "none";
  $("tumblefinish").disabled = !s.finish_ready;
  $("bias").textContent = s.bias.map(v => v.toFixed(2)).join(", ");
  $("gaps").textContent = s.gaps;
  const clipped = s.gyro_clipped_samples, clipStatus = $("gyroclip");
  clipStatus.hidden = clipped == null;
  clipStatus.classList.toggle("warning", clipped > 0);
  const clipText = clipped > 0
    ? "Gyro clipped. Samples at the sensor limit since startup: " + clipped
    : "Gyro clipping: 0 samples since startup";
  if (clipStatus.textContent !== clipText) clipStatus.textContent = clipText;
  if (l) {
    $("turn").textContent = l.turn.toFixed(0) + "°";
    $("ypr").textContent = l.euler.map(v => v.toFixed(0) + "°").join(" / ");
  }
  showLog(s.log);
}

function showLog(l) {
  $("log").textContent = l.active ? "Stop recording" : "Start recording";
  $("log").className = l.active ? "primary" : "";
  $("logstat").textContent = recordingRequestError || l.error
    || (l.active ? "Recording " + l.name + " (" + l.seconds.toFixed(0) + " s elapsed)" : "");
  const link = !l.active && l.last;
  $("loglink").textContent = link ? "Open plots for recording " + l.last : "";
  if (link) $("loglink").href = "logs/" + l.last + "/plot.html";
  else $("loglink").removeAttribute("href");
}

const es = new EventSource("/stream");
es.onmessage = e => {
  latest = JSON.parse(e.data);
  positionSample(latest);
  if (latest.error_ut !== null) {
    fieldHistory.push({t: performance.now() / 1000, size: latest.error_ut, v: latest.error});
  }
  showSample(latest);
};
es.addEventListener("orientation", e => {
  orientationQuat = JSON.parse(e.data);
});
es.addEventListener("status", e => {
  state = JSON.parse(e.data);
  orientationQuat = state.orientation_quat;
  showShared();
  showSetup(state);
  $("reconnectwarning").hidden = !state.reconnect_warning;
  positionState(state);
  showSensorState(state);
});
(function frame() {
  const now = performance.now() / 1000;
  while (fieldHistory.length && fieldHistory[0].t < now - HIST_S) fieldHistory.shift();
  drawView(part("view"), latest, orientationQuat, state?.sensor_name === "MMC5983MA");
  if (state?.tumbling) {
    drawSweep(part("sweep"), state, orientationQuat || [1, 0, 0, 0], tumbleTrail);
  }
  drawCharts(HIST_S, state ? state.pass_ut : 5);
  drawPosition();
  requestAnimationFrame(frame);
})();
