"""Read the IMU or sensor PCB and reconnect after I²C errors.

The legacy Pair collects its optional comparison reading separately. In PCB
mode the hardware returns monotonic IMU and magnetic timestamps together.

Used by: earth_cancel.py.  Uses: hardware/icm20948.py; calls the tracker (a Pair), DataLog and Feed it's given.
"""

import sys
import time

from magtrack_src.config import I2C_RETRY_DELAY_S
from magtrack_src.hardware.icm20948 import IMU


def sensor_loop(bus, address, tracker, feed, log, stop, open_imu=IMU, *, timed_mag=False):
    first = True
    while not stop.is_set():
        imu = None
        try:
            imu = open_imu(bus, address)
            feed.connected, feed.error = True, None
            if not first:
                tracker.sensor_lost()
            first = False
            while not stop.is_set():
                if timed_mag:
                    accel, gyro, mag, now, measured_at = imu.read()
                    sample = tracker.update(accel, gyro, mag, now, mag_age=now - measured_at)
                else:
                    accel, gyro, mag = imu.read()
                    now = time.monotonic()
                    sample = tracker.update(accel, gyro, mag, now)
                log.add(now, accel, gyro, mag, sample, tracker.reading)
                if sample is not None:
                    sample["timestamp_ms"] = int(now * 1000)
                    feed.push(sample)
        except OSError as e:
            feed.connected, feed.error = False, str(e)
            print(f"IMU error ({e}); retrying in {I2C_RETRY_DELAY_S:g} s...", file=sys.stderr)
            stop.wait(I2C_RETRY_DELAY_S)
        finally:
            if imu is not None:
                imu.close()
