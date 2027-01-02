"""The core: turns sensor readings into orientation and error.

Knows nothing about I2C or the web.  ``update`` runs in the sensor loop; the
other methods are safe to call from the HTTP threads.

Used by: tracking/pair.py, earth_cancel.py.  Uses: orientation, calibration, tracking/reference_capture.py, geometry, config.
"""

import math
import threading
import uuid
from collections import deque
from datetime import datetime, timezone

from magtrack_src.tracking.reference_capture import ReferenceCapture
from magtrack_src.calibration.mounting import fit_axes
from magtrack_src.calibration.store import correction_id
from magtrack_src.config import (AHRS_BETA, BLOCK_SAMPLES, HISTORY_S, MAG_LATENCY_S, MAX_GAP_S,
                                 RATE_WINDOW_S, TUMBLE_MOTION_SETTLE_S)
from magtrack_src.geometry.vectors import (angle_deg, mat_vec, norm, quat_angle_deg, quat_between, quat_conj,
                      quat_from_gravity, quat_mul, quat_norm, quat_rotate, quat_to_euler, sub)
from magtrack_src.rotation_orientation.gyro_bias import GyroRest
from magtrack_src.rotation_orientation.madgwick import AdaptiveTiltGain, madgwick_step
from magtrack_src.rotation_orientation.map_frame import align_vectors, validate_frame
from magtrack_src.calibration.tumble import Tumble, fit_tumble

IDENTITY = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
NO_OFFSET = (0.0, 0.0, 0.0)
NO_GAINS = (1.0, 1.0, 1.0)


class GlobalCoordinateFieldEstimator:
    """Estimate the magnetic field in saved map axes and subtract the ambient reference."""

    def __init__(self, offset=None, bias=(0.0, 0.0, 0.0), store=None, gains=(1.0, 1.0, 1.0),
                 axes=None, fit_mounting=False, block_samples=BLOCK_SAMPLES,
                 use_calibration=True, require_coil_off=True, map_frame=None, gyro_clip_dps=None, adaptive_tilt=False,
                 tumble_max_turn_dps=None, mounting_handedness=1):
        self._lock = threading.Lock()
        # Controls take this before _lock. Fitting and sensor updates never hold
        # it; applying/saving a result and clearing it must happen in order.
        self._calibration_commit_lock = threading.Lock()
        self._calibration_revision = 0
        self.axes = axes or IDENTITY              # sensor -> board; applied after the offset
        self._mounting_handedness = mounting_handedness
        self._fit_mounting = fit_mounting         # True: a tumble replaces ``axes``
        self.mounted = axes is not None or not fit_mounting
        self.use_calibration = use_calibration    # False: readings as they came, only ``axes`` applied
        self._block_samples = block_samples
        self.gains = tuple(gains)                 # per-axis, applied to every reading first
        self.offset = offset                      # d, or None until a tumble
        self.saved_coil_off_ambient_field_ut = None               # coil-off measurement in global coordinates
        self.bias = tuple(bias)
        self.message = None
        self.gaps = 0
        self._gyro_clip_dps = gyro_clip_dps
        self._gyro_clipped_samples = 0 if gyro_clip_dps is not None else None
        self.rate_hz = 0.0                        # magnetometer readings per second
        self._rate_from = None
        self._rate_count = 0
        self._store = store                       # CalibrationFile, or None to save nothing
        self._q = None
        self._tilt_gain = AdaptiveTiltGain() if adaptive_tilt else None
        self._retilt = False                      # True after a reconnect: take tilt fresh, keep heading
        self._last_t = None
        self._q_ref = None
        self._t_ref = None
        self._hist = deque()
        self._tumble = None                       # Tumble while tumbling
        self._tumble_max_turn_dps = tumble_max_turn_dps
        self._tumble_ignore_until = -math.inf
        self._tumble_rejected_points = 0
        self.tumble_result = None
        self._require_coil_off = require_coil_off
        self._set_new_axes = False
        self._map_frame = validate_frame(map_frame) if map_frame is not None else None
        self._ambient_ready = False
        self._coil_on = False
        self._reference_id = None
        self._capture_q = None
        self._gravity = None
        self._reconnect_warning = False
        self._capture = None if require_coil_off else ReferenceCapture()
        self._rest = GyroRest()
        self._block = []
        self._peak = 0.0
        self._peak_deg = 0.0
        self._turn = 0.0

    @property
    def _offset_now(self):
        return self.offset if self.use_calibration else NO_OFFSET

    @property
    def _gains_now(self):
        return self.gains if self.use_calibration else NO_GAINS

    # -- sensor loop ---------------------------------------------------------
    def update(self, accel, gyro, mag, now, mag_age=MAG_LATENCY_S):
        """One reading, accel and gyro in their own axes; ``mag`` is ``None`` if
        not fresh, and was measured ``mag_age`` seconds ago.  Returns a view sample
        every ``block_samples`` magnetometer samples, otherwise ``None``."""
        with self._lock:
            if self._gyro_clip_dps is not None and any(abs(value) >= self._gyro_clip_dps for value in gyro):
                self._gyro_clipped_samples += 1
            self._gravity = tuple(accel)
            raw = mag
            if mag is not None:
                self._count_reading(now)
                mag = tuple(m * g for m, g in zip(mag, self._gains_now))
            if self._q is None:
                self._q = quat_from_gravity(accel)
            elif self._retilt:
                # back from a gap: keep the heading from before, and turn the board the
                # least that puts "up" where the accelerometer now says it is
                up_was = quat_rotate(quat_conj(self._q), (0.0, 0.0, 1.0))
                self._q = quat_norm(quat_mul(self._q, quat_between(accel, up_was)))
                self._retilt = False
            dt = 0.0 if self._last_t is None else now - self._last_t
            self._last_t = now
            if dt > MAX_GAP_S:
                self.gaps += 1
                dt = 0.0
            unbiased_gyro = sub(gyro, self.bias)
            beta = AHRS_BETA
            if self._tilt_gain is not None:
                beta = self._tilt_gain.update(self._q, unbiased_gyro, accel, dt)
            if dt > 0.0:
                g = [math.radians(rate) for rate in unbiased_gyro]
                self._q = madgwick_step(self._q, *g, *accel, dt, beta=beta)
            self._hist.append((now, self._q))
            while self._hist[0][0] < now - HISTORY_S:
                self._hist.popleft()
            measured_at = now - mag_age
            magnetic_pose = self._q_at(measured_at) if raw is not None else None
            if self._tumble is not None:
                if self._tumble_max_turn_dps is not None and norm(unbiased_gyro) > self._tumble_max_turn_dps:
                    self._tumble_ignore_until = now + TUMBLE_MOTION_SETTLE_S
                if magnetic_pose is not None:
                    if measured_at < self._tumble_ignore_until:
                        self._tumble_rejected_points += 1
                    else:
                        self._tumble.add(raw, magnetic_pose)

            bias = self._rest.add(gyro, now)
            if bias is not None:
                self.bias = bias
            if self._capture is not None:
                self._capture_step(mag if magnetic_pose is not None else None, now)
            if self._q_ref is None:
                return None

            q_rel = quat_norm(quat_mul(quat_conj(self._q_ref), self._q))
            self._turn = quat_angle_deg(quat_mul(quat_conj(self._capture_q or self._q_ref), self._q))
            if magnetic_pose is None:
                return None
            return self._sample(mag, magnetic_pose, q_rel)

    def _count_reading(self, now):
        self._rate_count += 1
        if self._rate_from is None:
            self._rate_from, self._rate_count = now, 0
        elif now - self._rate_from >= RATE_WINDOW_S:
            self.rate_hz = self._rate_count / (now - self._rate_from)
            self._rate_from, self._rate_count = now, 0

    def _q_at(self, when):
        for t, q in reversed(self._hist):
            if t <= when:
                return q
        return None

    def _sample(self, mag, magnetic_pose, q_rel):
        q_at_mag = quat_norm(quat_mul(quat_conj(self._q_ref), magnetic_pose))
        offset = self._offset_now
        u = sub(mag, offset) if offset is not None else mag
        self._block.append(quat_rotate(q_at_mag, mat_vec(self.axes, u)))
        if len(self._block) < self._block_samples:
            return None

        n = len(self._block)
        measured = tuple(sum(v[i] for v in self._block) / n for i in range(3))
        self._block = []
        yaw, pitch, roll = quat_to_euler(q_rel)
        out = {"quat": [round(v, 4) for v in q_rel],
               "euler": [round(yaw, 1), round(pitch, 1), round(roll, 1)],
               "turn": round(self._turn, 1),
               "measured": [round(v, 2) for v in measured],
               "measured_mag": round(norm(measured), 2),
               "saved_coil_off_ambient_field_ut": None, "error": None, "error_ut": None, "error_deg": None,
               "calibration_on": self.use_calibration}
        out.update(frame_id=self._map_frame["id"] if self._map_frame else None,
                   reference_id=self._reference_id, correction_id=self._correction_id(),
                   ambient_ready=self._ambient_ready, coil_on=self._coil_on,
                   reconnect_warning=self._reconnect_warning, coil_field=None)
        saved_ambient = self.saved_coil_off_ambient_field_ut
        if saved_ambient is not None and offset is not None:
            error = sub(measured, saved_ambient)
            size = norm(error)
            off_by = angle_deg(measured, saved_ambient)
            self._peak = max(self._peak, size)
            self._peak_deg = max(self._peak_deg, off_by)
            out.update(saved_coil_off_ambient_field_ut=[round(v, 2) for v in saved_ambient],
                       saved_coil_off_ambient_field_magnitude_ut=round(norm(saved_ambient), 2),
                       error=[round(v, 2) for v in error],
                       error_ut=round(size, 2), peak=round(self._peak, 2),
                       error_deg=round(off_by, 2), peak_deg=round(self._peak_deg, 2))
            if self._ambient_ready and self._coil_on:
                out["coil_field"] = error
        return out

    def _capture_step(self, mag, now):
        done = self._capture.add(self._q, mag, now)
        if done is None:
            return
        self._capture = None
        u, q = done
        set_new_axes, self._set_new_axes = self._set_new_axes, False
        offset = self._offset_now
        corrected = mat_vec(self.axes, sub(u, offset)) if offset is not None else None
        if not self._require_coil_off:
            self._save_ambient_measurement(q, corrected)
            return
        try:
            if corrected is None or not self.mounted:
                raise ValueError("Complete magnetometer calibration and mounting alignment before measuring the ambient field.")
            if self._map_frame is None or set_new_axes:
                align_vectors(self._gravity, corrected, self._gravity, corrected)
                self._map_frame = {"id": uuid.uuid4().hex, "gravity": self._gravity,
                                   "global_axes_coil_off_ambient_field_ut": corrected, "correction_id": self._correction_id(),
                                   "axes_set_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            elif self._map_needs_rebuild():
                # Compare fields in the new capture's axes while keeping the
                # old coil model and its incompatible corrections out of use.
                self._save_ambient_measurement(q, corrected)
                self.message = "Sensor corrections changed. Field comparison is ready. Set new global axes to resume position tracking."
                self._reconnect_warning = False
                return
            board_to_map = align_vectors(self._gravity, corrected, self._map_frame["gravity"],
                                         self._map_frame["global_axes_coil_off_ambient_field_ut"])
            reference_q = quat_mul(q, quat_conj(board_to_map))
            self._save_ambient_measurement(reference_q, quat_rotate(board_to_map, corrected))
            self._ambient_ready = True
            self._reconnect_warning = False
        except ValueError as error:
            self._ambient_ready = False
            self.message = str(error)

    def _save_ambient_measurement(self, q, field_ut):
        self._q_ref = q
        self._capture_q = self._q
        self._reference_id = uuid.uuid4().hex
        self._t_ref = self._last_t
        self.saved_coil_off_ambient_field_ut = field_ut
        self._block = []
        self._peak = self._peak_deg = 0.0

    # -- control side --------------------------------------------------------
    def _correction_id(self):
        return correction_id(self.offset, self.gains, self.axes, self.use_calibration)

    def _map_needs_rebuild(self):
        return self._map_frame is not None and self._map_frame["correction_id"] != self._correction_id()

    def map_frame(self):
        with self._lock:
            return dict(self._map_frame) if self._map_frame else None

    def set_coil_power(self, on):
        with self._lock:
            if on and (not self._ambient_ready or self._capture is not None or self._tumble is not None):
                raise ValueError("Turn the coil off and finish the ambient measurement before starting tracking.")
            self._coil_on = bool(on)
            self._block = []

    def new_map(self):
        with self._calibration_commit_lock, self._lock:
            self._calibration_revision += 1
            self._tumble = None
            self._map_frame = None
            self._invalidate_ambient()
            self.message = "New map: calibrate the sensors if needed, then measure the ambient field with the coil off."

    def _invalidate_ambient(self):
        self._set_new_axes = False
        self.saved_coil_off_ambient_field_ut = None
        self._ambient_ready = False
        self._reference_id = None
        self._coil_on = False
        self._block = []
        self._capture = None if self._require_coil_off else ReferenceCapture()

    def dismiss_reconnect_warning(self):
        with self._lock:
            self._reconnect_warning = False

    def capture_ambient_field(self, coil_off_confirmed=False, *, set_new_axes=False):
        """Explicit coil-off capture in the application; generic diagnostic capture otherwise."""
        with self._lock:
            if self._require_coil_off and coil_off_confirmed is not True:
                raise ValueError("Confirm that the electromagnet is switched off before measuring the ambient field.")
            if self._capture is not None and self._require_coil_off:
                raise ValueError("An ambient capture is already in progress.")
            if set_new_axes and self._coil_on:
                raise ValueError("Pause tracking with the coil off before setting new global axes.")
            if self._tumble is not None:
                raise ValueError("Finish or cancel sensor calibration first.")
            self._ambient_ready = False
            self._coil_on = False
            self.message = None
            self._set_new_axes = set_new_axes
            self._capture = ReferenceCapture()

    def set_calibration(self, on):
        """Use the tumble's midpoints and corrections, or the readings as they came.
        The reference used the old correction, so it must be captured again."""
        with self._calibration_commit_lock, self._lock:
            if self._tumble is not None:
                raise ValueError("Finish or cancel the magnetometer calibration before changing its corrections.")
            self._calibration_revision += 1
            self.use_calibration = on
            self._invalidate_ambient()
            self.message = None

    def last_tumble(self):
        return self._store.last_tumble() if self._store is not None else None

    def tumble_start(self):
        with self._calibration_commit_lock, self._lock:
            self._calibration_revision += 1
            if self._require_coil_off:
                self._invalidate_ambient()
            self._tumble = Tumble()
            self._tumble_ignore_until = -math.inf
            self._tumble_rejected_points = 0
            self.tumble_result = None
            self.message = None

    def tumble_cancel(self):
        with self._calibration_commit_lock, self._lock:
            self._calibration_revision += 1
            self._tumble = None

    def tumble_finish(self):
        """Fit outside locks; apply/save only if no later control superseded it.

        Reset, cancellation, another tumble or a correction toggle invalidates
        an unfinished calculation. Saving and Reset are serialized, without
        blocking sensor updates on disk I/O. A new reference capture follows
        an applied fit, including a completed fit with a poor quality flag.
        """
        with self._lock:
            t = self._tumble
            if t is None:
                raise ValueError("No magnetometer calibration is in progress.")
            if not t.ready:
                raise ValueError("Keep rotating the board through all orientations. More field directions or magnetic readings are needed for calibration.")
            self._tumble = None
            revision = self._calibration_revision
        failure = None
        try:
            result = fit_tumble(t.points)
            offset = tuple(c * g for c, g in zip(result["center"], result["gains"]))
            centred = [tuple(m * g - o for m, g, o in zip(p, result["gains"], offset)) for p in t.points]
            result["mounting"] = fit_axes(centred, t.quats, self._mounting_handedness)
        except ValueError as e:
            result = None
            failure = f"Magnetometer calibration failed: {e}"
        with self._calibration_commit_lock:
            with self._lock:
                if revision != self._calibration_revision:
                    return
                self.message = failure
                if result is not None:
                    self.gains = tuple(result["gains"])
                    self.offset = offset
                    if self._fit_mounting:
                        self.axes = result["mounting"]["axes"]
                        self.mounted = True
                    self._invalidate_ambient()
                    self.tumble_result = result
                    self._block = []
                    bias = self.bias
            if self._store is not None:
                try:
                    self._store.log_tumble(t.points, result)
                    if result is not None:
                        self._store.save(offset, bias, result["gains"])
                        if self._fit_mounting:
                            self._store.save_axes(result["mounting"]["axes"])
                except (OSError, ValueError) as e:
                    with self._lock:
                        self.message = (f"{failure} Couldn't save the failed attempt: {e}" if failure else
                                        f"Magnetometer calibration applied, but could not save all calibration files: {e}")
                    raise

    def reset_calibration(self):
        """Clear corrections and cancel collection or fitting; retain mounting.

        Wait for any already-committed save before deleting its files. A fit
        still calculating is invalidated and will neither apply nor save.
        """
        with self._calibration_commit_lock:
            with self._lock:
                self._calibration_revision += 1
                self.gains = (1.0, 1.0, 1.0)
                self.offset = self.saved_coil_off_ambient_field_ut = None
                self._invalidate_ambient()
                self.bias = (0.0, 0.0, 0.0)
                self._tumble = self.tumble_result = None
                self._block = []
                self._peak = self._peak_deg = 0.0
                self.message = "Sensor calibration cleared. Rest the board for about a second to estimate the gyroscope zero rate, then click Calibrate magnetometers."
            if self._store is not None:
                try:
                    self._store.clear()
                except OSError as e:
                    with self._lock:
                        self.message = f"Couldn't delete the saved calibration: {e}"

    def sensor_lost(self):
        """Keep the estimate through a gap; heading motion is unobserved and warned."""
        with self._lock:
            self._last_t = None                   # no gyro across the gap, and not a loop gap
            self._hist.clear()                    # orientations from before the gap
            self._block = []
            self._retilt = self._q is not None
            self._reconnect_warning = True
            if self._capture is not None:         # a capture cut off by the gap starts over
                self._capture = ReferenceCapture()
            self.message = "Sensor reconnected. Continuing the previous estimate; turning during the gap was not measured. Re-measure the ambient field with the coil off to recover orientation."

    def _tumble_now(self):
        now = self._tumble.now if self._tumble else None
        return None if now is None else [round(v, 3) for v in now]

    def _orientation_quat(self):
        if self._q is None:
            return None
        q = (quat_norm(quat_mul(quat_conj(self._q_ref), self._q))
             if self._q_ref is not None else self._q)
        return [round(v, 4) for v in q]

    def orientation_quat(self):
        with self._lock:
            return self._orientation_quat()

    def status(self):
        with self._lock:
            c = self._capture
            age = None
            if self._t_ref is not None and self._last_t is not None:
                age = round(self._last_t - self._t_ref, 1)
            return {
                "orientation_quat": self._orientation_quat(),
                "capturing": "coil_off_ambient" if c else None,
                "ambient_ready": self._ambient_ready,
                "map_needs_rebuild": self._map_needs_rebuild(),
                "coil_on": self._coil_on,
                "reference_id": self._reference_id,
                "frame_id": self._map_frame["id"] if self._map_frame else None,
                "correction_id": self._correction_id(),
                "reconnect_warning": self._reconnect_warning,
                "capture_s": round(self._last_t - c.start, 1)
                             if c and c.start is not None else 0.0,
                "tumbling": self._tumble is not None,
                "tumble_motion_rejected": self._tumble is not None and self._last_t is not None
                                          and self._last_t < self._tumble_ignore_until,
                "tumble_rejected_points": self._tumble_rejected_points if self._tumble else 0,
                "tumble_points": len(self._tumble.points) if self._tumble else 0,
                "tumble_coverage": round(self._tumble.coverage, 3) if self._tumble else 0.0,
                "tumble_ready": self._tumble.ready if self._tumble else False,
                "tumble_counting": self._tumble.counting if self._tumble else False,
                "tumble_swept": sorted(self._tumble.swept) if self._tumble else [],
                "tumble_now": self._tumble_now(),
                "tumble_swing": [round(v, 1) for v in self._tumble.swing] if self._tumble else [0.0] * 3,
                "tumble_result": self.tumble_result,
                "gains": [round(v, 4) for v in self.gains],
                "calibration_on": self.use_calibration,
                "mounted": self.mounted,
                "have_offset": self.offset is not None,
                "offset": None if self.offset is None else [round(v, 2) for v in self.offset],
                "saved_coil_off_ambient_field_ut": None if self.saved_coil_off_ambient_field_ut is None else [round(v, 2) for v in self.saved_coil_off_ambient_field_ut],
                "bias": [round(v, 3) for v in self.bias],
                "ref_age_s": age,
                "gaps": self.gaps,
                "gyro_clipped_samples": self._gyro_clipped_samples,
                "rate_hz": round(self.rate_hz, 1),
                "message": self.message,
            }
