"""Absolute coil-field lookup, calibration collection, ambiguity policy and storage.

No sensor starting position is assumed. Map directions are saved separately
from position. Older reference-relative files are never reinterpreted.
"""

import threading
from pathlib import Path
from uuid import uuid4

from magtrack_src.config import (LOCATE_CENTER_SLACK_CM, LOCATE_MAX_MISMATCH_UT, LOCATE_MIN_POINTS,
                                LOCATE_POINT_SAMPLES, LOCATE_POINT_MAX_SPREAD_UT, LOCATE_RANGE_CM,
                                LOCATE_PREVIEW_HALF_LENGTH_CM, LOCATE_PREVIEW_STRENGTH_UT_CM2,
                                LOCATE_PREVIEW_START_CM, LOCATE_PREVIEW_MISMATCH_UT)
from magtrack_src.geometry.vectors import norm, sub
from magtrack_src.rotation_orientation.map_frame import validate_frame
from magtrack_src.persistence import read_json_object, temporary_json
from magtrack_src.position.coil_model import Coil, mm_per_ut, scale_vector
from magtrack_src.position.coil_fit import fit_coil, least_squares
from magtrack_src.position.field_lookup import FieldLookup
from magtrack_src.position.position_solver import check_points, left_out_check, solve
from magtrack_src.position.measurements import CoilCalibrationMeasurement
from magtrack_src.validation import finite_number, vector3


class GlobalCoordinatePositionEstimator:
    """Match the estimated coil field to candidate positions in saved map coordinates."""

    def __init__(self, path=None, *, preview=False):
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self._revision = 0
        self._points_revision = uuid4().hex
        self._reference_id = None
        self._selection_revision = 0
        self._seen_references = set()
        self._path = Path(path) if path else None
        self.frame = None
        self.points, self.checks = [], []
        self.coil, self._lookup = None, None
        self.message = None
        self.fitting = False
        self._legacy = False
        self._capture = None
        self._last = None
        self._choices = []
        self._preview_lookup = None
        self._preview_polarity = 1
        self._load()
        if preview:
            provisional = Coil((0, 0, 0), (LOCATE_PREVIEW_STRENGTH_UT_CM2, 0, 0),
                               LOCATE_PREVIEW_HALF_LENGTH_CM)
            self._preview_lookup = FieldLookup(provisional, LOCATE_RANGE_CM, spacing_cm=2.0)

    def correct_saved_field_polarity(self, correction_ids):
        """At startup, rebase a matching map onto the corrected magnetic sign."""
        if self.frame is None or self.frame["correction_id"] not in correction_ids:
            return
        new_id = correction_ids[self.frame["correction_id"]]
        self.frame = {**self.frame, "correction_id": new_id,
                      "ambient_field": scale_vector(self.frame["ambient_field"], -1)}
        self.points = [point._replace(coil_field_ut=scale_vector(point.coil_field_ut, -1))
                       for point in self.points]
        if self.coil is not None:
            self.coil = Coil(self.coil.center, scale_vector(self.coil.s, -1), self.coil.half_length)
            self._lookup = FieldLookup(self.coil, LOCATE_RANGE_CM)

    def resume_pending_fit(self):
        """Restart a saved fit after loading the frame and sensor polarity."""
        with self._lock:
            distinct = len({point.position_cm for point in self.points})
            if self.frame is not None and self.coil is None and not self.fitting and distinct >= LOCATE_MIN_POINTS:
                self._start_fit()

    def configure_frame(self, frame, *, replace=False):
        frame = validate_frame(frame)
        with self._lock:
            if self.frame and self.frame["id"] == frame["id"]:
                return
            if replace:
                self._clear_points()
            elif self.frame and self.points:
                raise ValueError("Set new global axes before changing the saved directions.")
            self.frame = frame
            self._revision += 1
            self._last, self._choices = None, []
            save = not self._legacy
        if save:
            self._save_later()

    def update(self, sample):
        invalid = lambda text: {"position": None, "why": text, "history_based": False,
                                "ambiguous": False, "alternatives": [],
                                "reconnect_warning": bool(sample.get("reconnect_warning"))}
        if not sample.get("ambient_ready"):
            return invalid("Measure the ambient field with the electromagnet switched off.")
        if not sample.get("coil_on"):
            return invalid("Switch the electromagnet on, then confirm Coil is on to start tracking.")
        try:
            field = vector3(sample.get("coil_field"), "coil field")
        except ValueError:
            return invalid("Magnetic reading is invalid. Three finite coil-field components are required.")
        with self._lock:
            if not self.frame or sample.get("frame_id") != self.frame["id"]:
                return invalid("The measurement and coil model use different map axes. Measure the ambient field again.")
            if sample.get("correction_id") != self.frame["correction_id"]:
                return invalid("Sensor corrections changed. Set new global axes, then record the coil measurements again.")
            if not sample.get("reference_id"):
                return invalid("The ambient measurement has no identifier. Measure it again.")
            if sample["reference_id"] != self._reference_id:
                if sample["reference_id"] in self._seen_references:
                    return invalid("This reading belongs to an obsolete ambient measurement.")
                if self._reference_id is not None and self._capture is not None:
                    self._capture = None
                    self.message = "Field recording cancelled because the ambient measurement changed."
                self._reference_id = sample["reference_id"]
                self._seen_references.add(self._reference_id)
                self._selection_revision += 1
                self._last, self._choices = None, []
            if self._capture is not None:
                self._capture_step(field)
            lookup, coil, previous = self._lookup, self.coil, self._last
            preview = lookup is None and self._preview_lookup is not None
            target, tolerance = field, LOCATE_MAX_MISMATCH_UT
            if preview:
                lookup, coil = self._preview_lookup, self._preview_lookup.coil
                target = scale_vector(field, self._preview_polarity)
                tolerance = LOCATE_PREVIEW_MISMATCH_UT
                if previous is None:
                    previous = (LOCATE_PREVIEW_START_CM, 0, 0)
            revision, reference_id = self._revision, self._reference_id
            selection_revision = self._selection_revision
        if lookup is None or coil is None:
            return invalid("No coil model is ready. Record fields at measured positions, or wait for the model and lookup table.")
        try:
            matches = lookup.matches(target, tolerance, previous)
            matches = [(vector3(p, "position"), finite_number(miss, "field mismatch")) for p, miss in matches
                       if 0 <= miss <= tolerance]
        except (ValueError, OverflowError, ZeroDivisionError):
            return invalid("The position calculation produced invalid numbers. Waiting for a valid reading.")
        with self._lock:
            if (revision != self._revision or reference_id != self._reference_id or
                selection_revision != self._selection_revision):
                return invalid("Calibration or ambient measurement changed during lookup. Waiting for a new reading.")
            if not matches:
                self._choices = []
                if preview:
                    return invalid("The field does not match the preview coil. Check the coil axis or flip preview polarity.")
                return invalid("No position matches the measured coil field within the allowed tolerance.")
            if previous is None and len(matches) > 1:
                self._choices = [p for p, _ in matches]
                result = invalid(
                    "The coil field can match mirrored positions about the coil center. "
                    "Hold still and choose the position where the sensor actually is."
                )
                result["ambiguous"] = True
                result["candidates"] = result["alternatives"] = [list(p) for p in self._choices]
                return result
            p, miss = min(matches, key=lambda match: norm(sub(match[0], previous))) if previous else matches[0]
        try:
            sensitivity = finite_number(mm_per_ut(coil, p), "position sensitivity")
            distance = finite_number(norm(p), "distance from coil")
        except (ValueError, OverflowError):
            return invalid("The position calculation produced invalid sensitivity or distance.")
        ambiguous = len(matches) > 1
        alternatives = [candidate for candidate, _ in matches
                        if norm(sub(candidate, p)) > 0.5]
        history = ambiguous or sensitivity > 4.0
        warning = None
        if ambiguous and preview:
            warning = "Preview follows the starting side and movement history."
        elif ambiguous:
            warning = (f"AMBIGUOUS FIELD: {len(matches)} candidate positions match this reading. "
                       "The displayed position is selected using the previous estimate; "
                       "this measurement alone does not distinguish them.")
        elif sensitivity > 4.0:
            warning = ("POSITION IS WEAKLY DETERMINED: small field changes can represent large movement; "
                       "the estimate may be unstable.")
        result = {"position": [round(v, 2) for v in p], "from_coil_cm": round(distance, 1),
                  "mismatch_ut": round(miss, 2), "mm_per_ut": round(min(sensitivity, 999.0), 1),
                  "ambiguous": ambiguous, "alternatives": [list(candidate) for candidate in alternatives],
                  "history_based": history, "reconnect_warning": bool(sample.get("reconnect_warning")),
                  "warning": warning, "preview": preview}
        with self._lock:
            if (revision != self._revision or reference_id != self._reference_id or
                selection_revision != self._selection_revision):
                return invalid("Calibration or ambient measurement changed during lookup. Waiting for a new reading.")
            self._last, self._choices = p, alternatives
        return result

    def flip_preview_polarity(self):
        with self._lock:
            if self._preview_lookup is None or self.coil is not None:
                raise ValueError("Preview polarity is available while the default coil model is in use.")
            self._preview_polarity *= -1
            self._selection_revision += 1
            self._last, self._choices = None, []

    def choose_position(self, position, reference_id):
        p = vector3(position, "selected position")
        with self._lock:
            if reference_id != self._reference_id or not self._choices:
                raise ValueError("The matching choices changed. Hold still and select a current matching position.")
            nearest = min(self._choices, key=lambda q: norm(sub(p, q)))
            if norm(sub(p, nearest)) > 1.0:
                raise ValueError("That position no longer matches the current reading. Hold still and choose again.")
            self._last, self._choices = nearest, []
            self._selection_revision += 1

    def forget_position(self):
        with self._lock:
            self._selection_revision += 1
            self._last, self._choices, self._capture = None, [], None

    def _capture_step(self, field):
        p, fields = self._capture
        fields.append(field)
        if len(fields) < LOCATE_POINT_SAMPLES:
            return
        self._capture = None
        mean = tuple(sum(v[i] for v in fields) / len(fields) for i in range(3))
        spread = max(norm(sub(v, mean)) for v in fields)
        if spread > LOCATE_POINT_MAX_SPREAD_UT:
            self.message = f"Measurement not saved: the field varied by {spread:.1f} microtesla. Hold still and try again."
            return
        self.points.append(CoilCalibrationMeasurement(p, mean, spread))
        self.message = None
        self._start_fit()

    def capture_point(self, position):
        p = vector3(position, "measurement position")
        with self._lock:
            if self._legacy:
                raise ValueError("The saved measurements use an older reference-relative format. Delete them before recording new measurements.")
            if self.frame is None:
                raise ValueError("Measure the coil-off ambient field before recording coil measurements.")
            if self._capture is not None:
                raise ValueError("A field recording is already in progress.")
            self._capture = (p, [])
            self.message = None

    def cancel_capture(self):
        with self._lock:
            self._capture = None

    def edit_point(self, index, position, points_revision):
        """Change the saved coordinates while retaining the captured field."""
        p = vector3(position, "measurement position")
        with self._lock:
            if points_revision != self._points_revision or type(index) is not int or not 0 <= index < len(self.points):
                raise ValueError("The measurements changed. Open the point again before editing it.")
            if self._capture is not None:
                raise ValueError("Finish or cancel the current field recording before editing a point.")
            existing = self.points[index]
            if p == existing.position_cm:
                return
            self.points[index] = existing._replace(position_cm=p)
            self.message = None
            self._start_fit(save_without_fit=False)
        # Persist the correction even if the replacement model is still fitting.
        self._save()

    def remove_point(self, index):
        with self._lock:
            if not 0 <= index < len(self.points):
                raise ValueError("The selected measurement no longer exists.")
            del self.points[index]
            self._start_fit()

    def clear_points(self, new_frame=False):
        with self._lock:
            self._clear_points()
            if new_frame:
                self.frame = None
        self._save()

    def _clear_points(self):
        self._revision += 1
        self._selection_revision += 1
        self._capture, self._last, self.coil, self._lookup = None, None, None, None
        self.points, self.checks, self._choices = [], [], []
        self._points_revision = uuid4().hex
        self.fitting, self._legacy = False, False
        self.message = None
        self._reference_id = None
        self._seen_references.clear()

    def _start_fit(self, *, save_without_fit=True):
        self._revision += 1
        self._points_revision = uuid4().hex
        self.coil, self._lookup, self._last, self._choices = None, None, None, []
        self.checks = []
        points = [(point.position_cm, point.coil_field_ut) for point in self.points]
        if len({p for p, _ in points}) < LOCATE_MIN_POINTS:
            self.fitting = False
            if save_without_fit:
                self._save_later()
            return
        self.fitting = True
        threading.Thread(target=self._fit, args=(points, self._revision), daemon=True).start()

    def _fit(self, points, revision):
        try:
            coil = fit_coil(points)
            Coil.from_dict(coil.as_dict())  # validate before installing a numerical result
            checks = list(zip(check_points(coil, points), left_out_check(coil, points)))
            for pair in checks:
                for value in pair:
                    if value is not None and finite_number(value, "position check") < 0:
                        raise ValueError("position checks cannot be negative")
            lookup = FieldLookup(coil, LOCATE_RANGE_CM)
            message = None
        except (ValueError, OverflowError, ZeroDivisionError) as error:
            coil, lookup, checks, message = None, None, [], f"Could not calculate the coil model: {error}"
        with self._lock:
            if revision != self._revision:
                return
            self._revision += 1
            self.coil, self._lookup, self.checks, self.message = coil, lookup, checks, message
            self._last, self._choices = None, []
            self.fitting = False
        self._save()

    def _save_later(self):
        threading.Thread(target=self._save, daemon=True).start()

    def _save(self):
        if self._path is None:
            return
        with self._save_lock:
            while not self._write():
                pass

    def _write(self):
        with self._lock:
            if self._legacy:
                return True
            revision = self._revision
            data = {"format_version": 2, "field_kind": "absolute_coil_field", "frame": self.frame,
                    "points": [{"position": p.position_cm, "coil_field_ut": p.coil_field_ut,
                                "spread_ut": p.max_field_deviation_ut} for p in self.points],
                    "coil": self.coil.as_dict() if self.coil else None, "checks": self.checks}
        try:
            with temporary_json(self._path, data) as tmp:
                with self._lock:
                    if revision == self._revision:
                        tmp.replace(self._path)
                        return True
            return False
        except (OSError, ValueError) as error:
            with self._lock:
                if revision == self._revision:
                    self.message = f"Couldn't save the coil calibration: {error}"
                    return True
            return False

    def _load(self):
        if self._path is None:
            return
        try:
            data = read_json_object(self._path)
            if data.get("format_version") != 2 or data.get("field_kind") != "absolute_coil_field":
                self._legacy = True
                raise ValueError("Older reference-relative measurements cannot be used as absolute coil fields. Record new coil calibration; the original file was kept.")
            frame = validate_frame(data["frame"]) if data.get("frame") is not None else None
            if not isinstance(data["points"], list):
                raise ValueError("coil measurements must be a list")
            points = []
            for entry in data["points"]:
                if not isinstance(entry, dict):
                    raise ValueError("each coil measurement must be an object")
                spread = finite_number(entry.get("spread_ut", 0), "field variation")
                if spread < 0:
                    raise ValueError("field variation cannot be negative")
                points.append(CoilCalibrationMeasurement(vector3(entry["position"], "position"),
                              vector3(entry["coil_field_ut"], "coil field"), spread))
            coil = Coil.from_dict(data["coil"]) if data.get("coil") is not None else None
            checks = data.get("checks", [])
            if not isinstance(checks, list):
                raise ValueError("checks must be a list")
            parsed = []
            for pair in checks:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError("each check must contain two distances")
                pair = tuple(None if v is None else finite_number(v, "check distance") for v in pair)
                if any(v is not None and v < 0 for v in pair):
                    raise ValueError("check distances cannot be negative")
                parsed.append(pair)
            if parsed and len(parsed) != len(points):
                raise ValueError("checks must correspond to measurements")
            if (points or coil) and frame is None:
                raise ValueError("saved coil data needs its map axes")
            distinct = len({point.position_cm for point in points})
            if coil and len(points) > distinct and distinct < LOCATE_MIN_POINTS:
                coil, parsed = None, []
                self.message = f"Saved fit needs {LOCATE_MIN_POINTS} distinct positions. Kept all recorded measurements."
            lookup = FieldLookup(coil, LOCATE_RANGE_CM) if coil else None
            self.frame, self.points, self.coil, self.checks, self._lookup = frame, points, coil, parsed, lookup
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, OverflowError) as error:
            self.message = f"Saved coil calibration was not loaded ({self._path.name}): {error}"

    def status(self):
        with self._lock:
            checks = self.checks if len(self.checks) == len(self.points) else [(None, None)] * len(self.points)
            coil = self.coil
            preview_polarity = None
            if coil is None and self._preview_lookup is not None:
                preview_polarity = self._preview_polarity
                nominal = self._preview_lookup.coil
                coil = Coil(nominal.center, scale_vector(nominal.s, preview_polarity), nominal.half_length)
            return {"preview_polarity": preview_polarity,
                    "frame_id": self.frame["id"] if self.frame else None,
                    "axes_set_at": self.frame.get("axes_set_at") if self.frame else None,
                    "reference_id": self._reference_id,
                    "legacy_calibration": self._legacy,
                    "points": [{"position": list(p.position_cm), "spread_ut": p.max_field_deviation_ut,
                                "off_mm": c[0], "left_out_mm": c[1]} for p, c in zip(self.points, checks)],
                    "points_revision": self._points_revision,
                    "min_points": LOCATE_MIN_POINTS,
                    "distinct_points": len({p.position_cm for p in self.points}),
                    "capturing": self._capture is not None,
                    "capture_done": len(self._capture[1]) / LOCATE_POINT_SAMPLES if self._capture else 0,
                    "fitting": self.fitting, "message": self.message, "range_cm": LOCATE_RANGE_CM,
                    "center_slack_cm": LOCATE_CENTER_SLACK_CM,
                    "candidates": [list(p) for p in self._choices],
                    "lookup_points": self._lookup.size if self._lookup else 0,
                    "coil": None if coil is None else {"center": list(coil.center), "axis": list(coil.axis),
                        "half_length": coil.half_length, "strength": coil.strength,
                        "north_pole": [c + coil.half_length * v for c, v in zip(coil.center, coil.axis)],
                        "south_pole": [c - coil.half_length * v for c, v in zip(coil.center, coil.axis)],
                        "center_off_cm": norm(coil.center)}}
