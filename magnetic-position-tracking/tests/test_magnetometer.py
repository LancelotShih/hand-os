import math
import random
import unittest

from magtrack_src.calibration.mounting import (determinant, mean_ambient_field, fit_axes, nearest_rotation, plain_mappings,
                                              turned_deg)
from magtrack_src.geometry.vectors import mat_vec, norm, quat_conj, quat_rotate, sub
from magtrack_src.hardware.mmc5983 import COUNTS_PER_UT, SET_AXES_HANDEDNESS, counts, field_ut
from tests.sim.sim_board import AMBIENT_FIELD, SimBoard, diagnostic_tracker


def about(axis, deg):
    """A rotation matrix about x, y or z."""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    a, b = [(1, 2), (2, 0), (0, 1)][axis]
    m = [[1.0 if r == k else 0.0 for k in range(3)] for r in range(3)]
    m[a][a], m[a][b], m[b][a], m[b][b] = c, -s, s, c
    return m


def times(a, b):
    return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]


def transpose(m):
    return [list(row) for row in zip(*m)]


# chip -> board: a quarter turn, 2.5 degrees of solder tilt, and a mirrored Z
QUARTER_TILTED = times(about(0, 2.5), times(about(1, -1.5), about(2, 90)))
MIRRORED = times(QUARTER_TILTED, [[1, 0, 0], [0, 1, 0], [0, 0, -1]])


class Mounting(unittest.TestCase):
    def tumble(self, chip_to_board, n=1500, noise=0.1):
        board = SimBoard(diagnostic_tracker(), gyro_bias=(0, 0, 0))
        points, quats = [], []
        random.seed(2)
        for i in range(n):
            u = i * .03
            for _ in range(10):
                board.step((90 * math.sin(.71 * u), 110 * math.sin(.53 * u + 1.3), 80 * math.sin(.37 * u)))
            b = quat_rotate(quat_conj(board.q), AMBIENT_FIELD)
            points.append(tuple(v + random.gauss(0, noise)
                                for v in mat_vec(transpose(chip_to_board), b)))
            quats.append(board.q)
        return points, quats

    def test_there_are_48_plain_mappings_half_mirrored(self):
        maps = plain_mappings()
        self.assertEqual(len({str(m) for m in maps}), 48)
        self.assertEqual(sum(determinant(m) < 0 for m in maps), 24)

    def test_nearest_rotation_undoes_a_stretch(self):
        m = about(2, 33)
        self.assertLess(turned_deg(nearest_rotation([[2 * v for v in r] for r in m]), m), 1e-6)

    def test_finds_the_quarter_turn_and_the_tilt(self):
        points, quats = self.tumble(QUARTER_TILTED)
        fit = fit_axes(points, quats)
        self.assertLess(turned_deg(fit["axes"], QUARTER_TILTED), 0.3)
        self.assertAlmostEqual(fit["tilt_deg"], turned_deg(QUARTER_TILTED, about(2, 90)), delta=0.3)
        self.assertLess(fit["spread_ut"], 1.0)

    def test_a_mirrored_chip_is_found_as_its_backwards_twin(self):
        points, quats = self.tumble(MIRRORED)
        fit = fit_axes(points, quats)
        backwards = [[-v for v in row] for row in MIRRORED]
        self.assertGreater(determinant(fit["axes"]), 0)
        self.assertLess(turned_deg(fit["axes"], backwards), 0.3)
        self.assertLess(fit["spread_ut"], 1.0)

    def test_mmc_handedness_recovers_the_physical_field_sign(self):
        points, quats = self.tumble(MIRRORED)
        fit = fit_axes(points, quats, SET_AXES_HANDEDNESS)
        self.assertLess(determinant(fit["axes"]), 0.0)
        self.assertLess(turned_deg(fit["axes"], MIRRORED), 0.3)
        recovered = mean_ambient_field(fit["axes"], points, quats)
        self.assertLess(norm(sub(recovered, AMBIENT_FIELD)), 0.2)

    def test_backwards_and_forwards_score_the_same(self):
        points, quats = self.tumble(QUARTER_TILTED)
        backwards = [[-v for v in row] for row in QUARTER_TILTED]
        self.assertAlmostEqual(norm(mean_ambient_field(QUARTER_TILTED, points, quats)),
                               norm(mean_ambient_field(backwards, points, quats)))

    def test_a_square_sensor_shows_almost_no_tilt(self):
        points, quats = self.tumble(about(2, 0))
        self.assertLess(fit_axes(points, quats)["tilt_deg"], 0.3)


class Driver(unittest.TestCase):
    def test_18_bit_counts(self):
        self.assertEqual(counts([0x80, 0x00, 0x80, 0x00, 0x80, 0x00, 0x00]), (131072,) * 3)
        self.assertEqual(counts([0x12, 0x34, 0x56, 0x78, 0x9A, 0xBC, 0b11011000]),
                         ((0x1234 << 2) | 3, (0x5678 << 2) | 1, (0x9ABC << 2) | 2))

    def test_the_pair_keeps_the_field_and_drops_the_drift(self):
        middle = 131072
        drift, field = 900, 8192                   # 8192 counts is half a gauss, 50 uT
        out = field_ut((middle + drift + field,) * 3, (middle + drift - field,) * 3)
        self.assertEqual(out, (field / COUNTS_PER_UT,) * 3)
        self.assertAlmostEqual(out[0], 50.0)
