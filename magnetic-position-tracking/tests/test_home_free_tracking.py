"""Coil-off startup, saved hardware axes, absolute lookup and explicit ambiguity."""
import math
import random
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from magtrack_src.config import LOCATE_PREVIEW_HALF_LENGTH_CM, LOCATE_PREVIEW_STRENGTH_UT_CM2
from magtrack_src.geometry.vectors import norm, quat_angle_deg, quat_conj, quat_mul, quat_rotate, sub
from magtrack_src.rotation_orientation.map_frame import align_vectors
from magtrack_src.position.coil_model import Coil
from magtrack_src.position.field_lookup import FieldLookup
from magtrack_src.position.global_coordinate_position_estimator import GlobalCoordinatePositionEstimator
from magtrack_src.position.measurements import CoilCalibrationMeasurement
from magtrack_src.tracking.global_coordinate_field_estimator import IDENTITY, GlobalCoordinateFieldEstimator
from tests.sim.sim_board import AMBIENT_FIELD, GYRO_BIAS, OFFSET, SimBoard, axis_quat

FRAME = {"id": "map", "gravity": [0, 0, 1], "global_axes_coil_off_ambient_field_ut": [17, -4, -43], "correction_id": "corrections"}
MODEL = Coil((0, 0, 0), (0, 23400, 0), 2.2)


def reading(field, reference="ambient-1", **changes):
    sample = {"ambient_ready": True, "coil_on": True, "frame_id": FRAME["id"],
              "correction_id": FRAME["correction_id"], "reference_id": reference,
              "coil_field": field, "reconnect_warning": False}
    sample.update(changes)
    return sample


class StartingOrientation(unittest.TestCase):
    def test_live_orientation_is_available_before_reference_capture(self):
        tracker = GlobalCoordinateFieldEstimator(OFFSET, GYRO_BIAS, require_coil_off=True)
        board = SimBoard(tracker)
        board.still(0.2)
        self.assertFalse(board.samples)

        before = tracker.status()["orientation_quat"]
        board.turn((0, 0, 1), 90, rate=60)
        after = tracker.status()["orientation_quat"]

        self.assertIsNotNone(before)
        self.assertIsNotNone(after)
        change = quat_mul(quat_conj(before), after)
        self.assertAlmostEqual(quat_angle_deg(change), 90, delta=5)

        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        sample_quat = board.samples[-1]["quat"]
        status_quat = tracker.status()["orientation_quat"]
        self.assertLess(norm(sub(sample_quat, status_quat)), 1e-4)

    def test_independently_specified_quarter_turn(self):
        # Current board x points along saved y; current y points along saved -x.
        q = align_vectors((0, 0, 1), (-4, -17, -43), (0, 0, 1), (17, -4, -43))
        self.assertLess(norm(sub(quat_rotate(q, (1, 0, 0)), (0, 1, 0))), 1e-9)
        self.assertLess(norm(sub(quat_rotate(q, (0, 1, 0)), (-1, 0, 0))), 1e-9)

    def test_arbitrary_rotations_recover_the_saved_hardware_axes(self):
        for axis, angle in (((1, 0, 0), 180), ((0, 0, 1), 180), ((1, 2, -3), 123), ((-1, 2, 1), -75)):
            q = axis_quat(axis, angle)
            g = quat_rotate(quat_conj(q), (0, 0, 1))
            b = quat_rotate(quat_conj(q), AMBIENT_FIELD)
            recovered = align_vectors(g, b, (0, 0, 1), AMBIENT_FIELD)
            for basis in ((1, 0, 0), (0, 1, 0), (0, 0, 1)):
                self.assertLess(norm(sub(quat_rotate(recovered, basis), quat_rotate(q, basis))), 1e-8)

    def test_parallel_or_zero_fields_do_not_invent_an_orientation(self):
        for field in ((0, 0, 40), (0, 0, 0), (0.1, 0, 40)):
            with self.assertRaises(ValueError):
                align_vectors((0, 0, 1), field, (0, 0, 1), (17, -4, -43))


class AbsoluteLookup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = FieldLookup(MODEL)

    def locator(self):
        loc = GlobalCoordinatePositionEstimator()
        loc.frame, loc.coil, loc._lookup = dict(FRAME), MODEL, self.table
        return loc

    def test_startup_requires_selection_and_history_is_warned(self):
        loc, p = self.locator(), (4, -11, 3)
        sample = reading(MODEL.field(p))
        first = loc.update(sample)
        self.assertIsNone(first["position"])
        self.assertGreaterEqual(len(first["candidates"]), 2)
        self.assertTrue(first["ambiguous"])
        self.assertEqual(first["alternatives"], first["candidates"])
        self.assertIn("mirrored positions", first["why"])
        self.assertIsNone(loc._last)
        loc.choose_position(p, sample["reference_id"])
        result = loc.update(sample)
        self.assertLess(norm(sub(result["position"], p)), 0.01)
        self.assertTrue(result["ambiguous"])
        self.assertTrue(result["alternatives"])
        self.assertIn("previous estimate", result["warning"])
        self.assertTrue(all(norm(sub(tuple(other), result["position"])) > 0.5
                               for other in result["alternatives"]))
        self.assertTrue(result["history_based"])
        self.assertIn("AMBIGUOUS", result["warning"])

    def test_can_switch_fitted_tracking_to_a_current_alternate(self):
        loc, p = self.locator(), (4, -11, 3)
        sample = reading(MODEL.field(p))
        loc.update(sample)
        loc.choose_position(p, sample["reference_id"])
        loc.update(sample)

        other = MODEL.mirror(p)
        self.assertTrue(any(norm(sub(candidate, other)) < 0.01
                            for candidate in loc.status()["candidates"]))
        loc.choose_position(other, sample["reference_id"])
        result = loc.update(sample)
        self.assertLess(norm(sub(result["position"], other)), 0.01)
        self.assertTrue(any(norm(sub(candidate, p)) < 0.01
                            for candidate in loc.status()["candidates"]))

    def test_no_match_does_not_publish_a_closest_position(self):
        loc = self.locator()
        loc._last = (4, -11, 3)
        loc._reference_id = "ambient-1"
        result = loc.update(reading((0, 0, 0)))
        self.assertIsNone(result["position"])
        self.assertIn("No position matches", result["why"])
        self.assertEqual(loc._last, (4, -11, 3))

    def test_new_capture_with_identical_values_still_requires_a_new_choice(self):
        loc, p = self.locator(), (4, -11, 3)
        sample = reading(MODEL.field(p))
        loc.update(sample)
        loc.choose_position(p, "ambient-1")
        self.assertIsNotNone(loc.update(sample)["position"])
        result = loc.update(reading(MODEL.field(p), reference="ambient-2"))
        self.assertIsNone(result["position"])
        with self.assertRaises(ValueError):
            loc.choose_position(p, "ambient-1")

    def test_fifteen_cm_is_not_a_tracking_cutoff(self):
        p = (10, -26, 5)
        matches = self.table.matches(MODEL.field(p), 0.01)
        self.assertTrue(any(norm(sub(p, match[0])) < 0.05 for match in matches))

    def test_middle_plane_exposes_more_than_two_matching_positions(self):
        matches = self.table.matches(MODEL.field((8, 0, 0)), 0.01)
        self.assertGreaterEqual(len(matches), 8)
        for p, miss in matches:
            self.assertLessEqual(miss, 0.01)

    def test_mismatched_sensor_corrections_are_blocked(self):
        result = self.locator().update(reading(MODEL.field((4, -11, 3)), correction_id="new-corrections"))
        self.assertIsNone(result["position"])
        self.assertIn("corrections changed", result["why"])

    def test_poles_have_opposite_field_polarity(self):
        loc = self.locator()
        poles = loc.status()["coil"]
        self.assertEqual(poles["north_pole"], [0, 2.2, 0])
        self.assertEqual(poles["south_pole"], [0, -2.2, 0])
        # Just beyond north the field leaves the pole; near south it enters it.
        self.assertGreater(MODEL.field((0, 3.2, 0))[1], 0)
        self.assertGreater(MODEL.field((0, -3.2, 0))[1], 0)


class CoilPreview(unittest.TestCase):
    def test_preview_starts_on_positive_x_and_tracks_motion_before_mapping(self):
        locator = GlobalCoordinatePositionEstimator(preview=True)
        locator.configure_frame(FRAME)
        default_coil = Coil((0, 0, 0), (LOCATE_PREVIEW_STRENGTH_UT_CM2, 0, 0), LOCATE_PREVIEW_HALF_LENGTH_CM)
        for position in ((12, 1, 0), (10, 2, 2)):
            result = locator.update(reading(default_coil.field(position)))
            self.assertTrue(result["preview"])
            self.assertLess(norm(sub(result["position"], position)), 0.5)
        self.assertIsNone(locator.coil)
        self.assertEqual(locator.status()["points"], [])
        self.assertEqual(locator.status()["preview_polarity"], 1)

        alternate = locator.status()["candidates"][0]
        locator.choose_position(alternate, "ambient-1")
        result = locator.update(reading(default_coil.field(position)))
        self.assertTrue(result["preview"])
        self.assertLess(norm(sub(result["position"], default_coil.mirror(position))), 0.5)
        self.assertEqual(locator.status()["preview_polarity"], 1)

        locator.flip_preview_polarity()
        self.assertEqual(locator.status()["coil"]["axis"], [-1, 0, 0])
        opposite = tuple(-v for v in default_coil.field(position))
        self.assertLess(norm(sub(locator.update(reading(opposite))["position"], position)), 0.5)


class CoilOffWorkflow(unittest.TestCase):
    def setUp(self):
        random.seed(31)

    def test_no_automatic_coil_on_reference_and_confirmation_is_required(self):
        tracker = GlobalCoordinateFieldEstimator(OFFSET, GYRO_BIAS, require_coil_off=True)
        board = SimBoard(tracker)
        board.still(0.5)
        self.assertIsNone(tracker.saved_coil_off_ambient_field_ut)
        self.assertFalse(tracker.status()["ambient_ready"])
        with self.assertRaises(ValueError):
            tracker.capture_ambient_field()
        with self.assertRaises(ValueError):
            tracker.set_coil_power(True)

    def test_restart_at_arbitrary_pose_recovers_axes_and_absolute_coil_field(self):
        first = GlobalCoordinateFieldEstimator(OFFSET, GYRO_BIAS, require_coil_off=True)
        board = SimBoard(first)
        first.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.6)
        frame = first.map_frame()
        self.assertIsNotNone(frame)
        loc = GlobalCoordinatePositionEstimator()
        loc.frame, loc.coil, loc._lookup = frame, MODEL, FieldLookup(MODEL)
        restarted = GlobalCoordinateFieldEstimator(OFFSET, GYRO_BIAS, require_coil_off=True, map_frame=frame)
        moved = SimBoard(restarted, q=axis_quat((1, 2, -1), 105), locator=loc)
        moved.pos = (5, -10, 3)  # Unknown startup location is never submitted.
        restarted.capture_ambient_field(coil_off_confirmed=True)
        moved.still(0.6)
        moved.coil = MODEL
        restarted.set_coil_power(True)
        moved.still(0.2)
        sample = moved.samples[-1]
        self.assertLess(norm(sub(sample["coil_field"], MODEL.field(moved.pos))), 1.5)
        choices = loc.status()["candidates"]
        self.assertTrue(choices)
        chosen = min(choices, key=lambda p: norm(sub(p, moved.pos)))
        loc.choose_position(chosen, sample["reference_id"])
        moved.still(0.1)
        self.assertLess(norm(sub(moved.samples[-1]["locate"]["position"], moved.pos)), 0.5)
        restarted.sensor_lost()
        moved.still(0.1)
        self.assertTrue(moved.samples[-1]["locate"]["reconnect_warning"])
        restarted.dismiss_reconnect_warning()
        self.assertFalse(restarted.status()["reconnect_warning"])

    def test_changed_corrections_require_an_explicit_new_map(self):
        tracker = GlobalCoordinateFieldEstimator(OFFSET, GYRO_BIAS, require_coil_off=True)
        board = SimBoard(tracker)
        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        tracker.set_calibration(False)
        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        self.assertFalse(tracker.status()["ambient_ready"])
        self.assertIn("corrections changed", tracker.message)
        self.assertTrue(tracker.status()["map_needs_rebuild"])
        self.assertIsNotNone(board.samples[-1]["saved_coil_off_ambient_field_ut"])
        self.assertIsNone(board.samples[-1]["coil_field"])
        tracker.new_map()
        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        self.assertTrue(tracker.status()["ambient_ready"])

    def test_repeated_tumble_recalibration_restores_field_comparison(self):
        tracker = GlobalCoordinateFieldEstimator(fit_mounting=True, require_coil_off=True)
        locator = GlobalCoordinatePositionEstimator()
        board = SimBoard(tracker, locator=locator)
        fitted = {"gains": (1.0, 1.0, 1.0)}
        with patch("magtrack_src.tracking.global_coordinate_field_estimator.Tumble") as tumble, \
             patch("magtrack_src.tracking.global_coordinate_field_estimator.fit_tumble") as fit, \
             patch("magtrack_src.tracking.global_coordinate_field_estimator.fit_axes", return_value={"axes": IDENTITY}):
            for center in (OFFSET, (OFFSET[0] + 1, *OFFSET[1:])):
                tumble.return_value = SimpleNamespace(ready=True, points=[], quats=[])
                fit.return_value = {**fitted, "center": center}
                tracker.tumble_start()
                tracker.tumble_finish()
                self.assertIsNone(tracker.saved_coil_off_ambient_field_ut)
                tracker.capture_ambient_field(coil_off_confirmed=True)
                board.still(0.5)
                sample = board.samples[-1]
                self.assertIsNotNone(sample["saved_coil_off_ambient_field_ut"])
                self.assertLess(sample["error_ut"], 1.0)
                if center == OFFSET:
                    original_frame = locator.frame
                    self.assertTrue(tracker.status()["ambient_ready"])
                    locator.points.append(CoilCalibrationMeasurement((10, 0, 0), (20, 2, 1), 0.1))

        self.assertEqual(locator.frame, original_frame)
        self.assertEqual(len(locator.points), 1)
        self.assertTrue(tracker.status()["map_needs_rebuild"])
        self.assertIsNone(sample["locate"]["position"])
        with self.assertRaises(ValueError):
            tracker.set_coil_power(True)

    def test_stale_empty_map_is_replaced_only_when_setting_new_axes(self):
        tracker = GlobalCoordinateFieldEstimator(OFFSET, GYRO_BIAS, require_coil_off=True)
        locator = GlobalCoordinatePositionEstimator(preview=True)
        board = SimBoard(tracker, locator=locator)
        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        previous_frame = locator.frame
        self.assertIsNotNone(previous_frame)

        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        self.assertEqual(locator.frame, previous_frame)

        tracker.set_calibration(False)
        tracker.capture_ambient_field(coil_off_confirmed=True)
        board.still(0.5)
        self.assertEqual(locator.frame, previous_frame)
        self.assertTrue(tracker.status()["map_needs_rebuild"])

        tracker.capture_ambient_field(coil_off_confirmed=True, set_new_axes=True)
        board.still(0.5)
        self.assertNotEqual(locator.frame["id"], previous_frame["id"])
        self.assertEqual(locator.frame, tracker.map_frame())
        self.assertTrue(tracker.status()["ambient_ready"])
        self.assertFalse(tracker.status()["map_needs_rebuild"])
        tracker.set_coil_power(True)
        self.assertTrue(tracker.status()["coil_on"])
        self.assertEqual(locator.status()["preview_polarity"], 1)
