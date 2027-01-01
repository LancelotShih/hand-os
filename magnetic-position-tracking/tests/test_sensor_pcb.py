import errno
import struct
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from magtrack_src.hardware.icm20600 import GYRO_CLIP_DPS, GYRO_COUNTS_PER_DPS
from earth_cancel import sensor_loop
from magtrack_src.hardware.mmc5983 import COUNTS_PER_UT
from magtrack_src.hardware.sensor_pcb import SensorPCB
from magtrack_src.tracking.global_coordinate_field_estimator import GlobalCoordinateFieldEstimator


class FakeBus:
    def __init__(self):
        self.masks = {0x71: 0, 0x73: 4}
        self.closed = False
        self.fail_read = False
        self.coil = None
        self.refuses_disable = None
        self.registers = {}

    def read_byte(self, address):
        if address not in self.masks:
            raise OSError(errno.EREMOTEIO, "switch unavailable")
        return self.masks[address]

    def write_byte(self, address, mask):
        self.read_byte(address)
        if address == self.refuses_disable and not mask:
            raise OSError(errno.EREMOTEIO, "switch refused write")
        self.masks[address] = mask

    def check_route(self):
        if self.masks.get(0x71) != 1 or self.masks.get(0x73, 0) != 0:
            raise AssertionError(f"Unexpected switch masks: {self.masks}")

    def read_byte_data(self, address, register):
        self.check_route()
        return 0x11

    def write_byte_data(self, address, register, value):
        self.check_route()
        self.registers[address, register] = value
        if address == 0x30 and register == 0x09 and value in (0x08, 0x10):
            self.coil = value

    def i2c_rdwr(self, write, read):
        self.check_route()
        register = write[0]
        if register == 0x2F:
            read[0] = 0x30
        elif register == 0x08:
            read[0] = 1
        elif register == 0x00:
            read[:] = [129 if self.coil == 0x08 else 127, 0, 128, 0, 128, 0, 0]
        else:
            raise AssertionError(f"Unexpected MMC register: {register}")

    def read_i2c_block_data(self, address, register, length):
        self.check_route()
        if self.fail_read:
            raise OSError("IMU disconnected")
        if (address, register, length) != (0x69, 0x3B, 14):
            raise AssertionError("Unexpected IMU read")
        return struct.pack(">7h", -16384, 8192, 0, 123, 328, -656, 0)

    def close(self):
        self.closed = True


def fake_smbus(bus):
    return SimpleNamespace(SMBus=lambda _: bus, i2c_msg=SimpleNamespace(
        write=lambda address, data: data, read=lambda address, length: [0] * length))


class PCBReading(unittest.TestCase):
    def test_reads_both_sensors_through_one_channel_and_clears_it_on_error(self):
        bus = FakeBus()
        with patch.dict(sys.modules, {"smbus2": fake_smbus(bus)}), patch("time.sleep"):
            pcb = SensorPCB(1, 0x69, switch=0x71, channel=0, mmc_address=0x30)
            self.assertEqual(bus.masks, {0x71: 0, 0x73: 0})
            accel, gyro, field, imu_at, measured_at = pcb.read()
            self.assertEqual(accel, (-1.0, 0.5, 0.0))
            self.assertEqual(bus.registers[0x69, 0x1B], 0x10)
            self.assertAlmostEqual(gyro[0], 10.0)
            self.assertAlmostEqual(gyro[1], -20.0)
            self.assertEqual(gyro[2], 0.0)
            self.assertEqual(field, (1024 / COUNTS_PER_UT, 0.0, 0.0))
            self.assertLessEqual(measured_at, imu_at)
            self.assertEqual(bus.masks, {0x71: 0, 0x73: 0})

            bus.fail_read = True
            with self.assertRaisesRegex(OSError, "IMU disconnected"):
                pcb.read()
            self.assertEqual(bus.masks, {0x71: 0, 0x73: 0})
            pcb.close()
            self.assertTrue(bus.closed)

    def test_reads_with_only_the_selected_switch_attached(self):
        bus = FakeBus()
        del bus.masks[0x73]
        with patch.dict(sys.modules, {"smbus2": fake_smbus(bus)}), patch("time.sleep"):
            pcb = SensorPCB(1, 0x69, switch=0x71, channel=0, mmc_address=0x30)
            try:
                self.assertEqual(pcb.read()[2], (1024 / COUNTS_PER_UT, 0.0, 0.0))
                self.assertEqual(bus.masks, {0x71: 0})
            finally:
                pcb.close()

    def test_refuses_to_open_when_the_other_switch_is_present_but_wont_clear(self):
        bus = FakeBus()
        bus.refuses_disable = 0x73
        with patch.dict(sys.modules, {"smbus2": fake_smbus(bus)}):
            with self.assertRaisesRegex(OSError, "Could not disable I²C switch 0x73"):
                SensorPCB(1, 0x69, switch=0x71, channel=0, mmc_address=0x30)
        self.assertTrue(bus.closed)
        self.assertEqual(bus.masks, {0x71: 0, 0x73: 4})

    def test_primary_tracker_and_locator_receive_the_timed_mmc_sample(self):
        stop = threading.Event()
        accel, gyro, field = (0, 0, 1), (0, 0, 0), (12, 23, 34)
        reading = {"reference_id": "ref", "correction_id": "correction",
                   "ambient_ready": True, "coil_on": True, "coil_field": field}
        primary = Mock()
        primary.update.return_value = reading.copy()
        primary.status.return_value = reading
        locator, feed, log, pcb = Mock(), Mock(), Mock(), Mock()
        pcb.read.return_value = accel, gyro, field, 10.0, 9.996
        feed.push.side_effect = lambda _: stop.set()

        sensor_loop(lambda: pcb, primary, locator, threading.Lock(), feed, log, stop, pcb=True)

        primary.update.assert_called_once_with(accel, gyro, field, 10.0, mag_age=10.0 - 9.996)
        locator.configure_frame.assert_called_once_with(primary.map_frame.return_value, replace=True)
        log.add.assert_called_once_with(10.0, accel, gyro, field, feed.push.call_args.args[0])
        self.assertNotIn("mmc", feed.push.call_args.args[0])
        self.assertEqual(locator.update.call_args.args[0]["coil_field"], field)
        self.assertEqual(feed.push.call_args.args[0]["timestamp_ms"], 10000)
        pcb.close.assert_called_once_with()

    def test_pcb_reconnect_and_reference_change_during_lookup(self):
        stop = threading.Event()
        first, reopened = Mock(), Mock()
        first.read.side_effect = OSError("bus error")
        reopened.read.return_value = (0, 0, 1), (0, 0, 0), (12, 23, 34), 10.0, 9.996
        open_pcb = Mock(side_effect=[first, reopened])
        primary, locator, feed, log = Mock(), Mock(), Mock(), Mock()
        reading = {"reference_id": "old", "correction_id": "correction",
                   "ambient_ready": True, "coil_on": True, "coil_field": (12, 23, 34)}
        primary.update.return_value = reading.copy()
        primary.status.side_effect = [reading, {**reading, "reference_id": "new", "reconnect_warning": True}]
        locator.update.return_value = {"position": [1, 2, 3]}
        feed.push.side_effect = lambda _: stop.set()

        with patch("earth_cancel.config.I2C_RETRY_DELAY_S", 0):
            sensor_loop(open_pcb, primary, locator, threading.Lock(), feed, log, stop, pcb=True)

        primary.sensor_lost.assert_called_once_with()
        first.close.assert_called_once_with()
        reopened.close.assert_called_once_with()
        self.assertTrue(feed.connected)
        self.assertIsNone(feed.error)
        result = feed.push.call_args.args[0]["locate"]
        self.assertIsNone(result["position"])
        self.assertTrue(result["reconnect_warning"])

    def test_gyro_clip_count_sticks_after_motion_and_counts_once_per_sample(self):
        tracker = GlobalCoordinateFieldEstimator(bias=(1, 0, 0), gyro_clip_dps=GYRO_CLIP_DPS)
        accel = (0, 0, 1)
        near_limit = 32766 / GYRO_COUNTS_PER_DPS
        negative_rail = -32768 / GYRO_COUNTS_PER_DPS
        tracker.update(accel, (-near_limit, 0, 0), None, 1.0)
        tracker.update(accel, (250, 0, 0), None, 1.005)
        self.assertEqual(tracker.status()["gyro_clipped_samples"], 0)
        tracker.update(accel, (GYRO_CLIP_DPS, negative_rail, 0), None, 1.01)
        tracker.update(accel, (0, 0, negative_rail), None, 1.02)
        tracker.update(accel, (0, 0, 0), None, 1.03)
        self.assertEqual(tracker.status()["gyro_clipped_samples"], 2)

    def test_fast_tumble_samples_are_skipped_until_motion_settles(self):
        tracker = GlobalCoordinateFieldEstimator(tumble_max_turn_dps=90)
        tracker.tumble_start()
        accel, field = (0, 0, 1), (12, 22, 35)
        tracker.update(accel, (0, 0, 0), field, 1.0, mag_age=0)
        tracker.update(accel, (65, 65, 0), field, 1.01, mag_age=0)
        tracker.update(accel, (0, 0, 0), field, 1.05, mag_age=0)
        status = tracker.status()
        self.assertTrue(status["tumble_motion_rejected"])
        self.assertEqual(status["tumble_points"], 1)
        self.assertEqual(status["tumble_rejected_points"], 2)

        tracker.update(accel, (0, 0, 0), field, 1.12, mag_age=0)
        status = tracker.status()
        self.assertFalse(status["tumble_motion_rejected"])
        self.assertEqual(status["tumble_points"], 2)
        self.assertEqual(status["tumble_rejected_points"], 2)
