"""ICM-20600 six-axis readings over an open SMBus."""

import struct
import time

WHO_AM_I = 0x75
PWR_MGMT_1, PWR_MGMT_2 = 0x6B, 0x6C
SMPLRT_DIV, CONFIG, GYRO_CONFIG, ACCEL_CONFIG, ACCEL_CONFIG2 = range(0x19, 0x1E)
ACCEL_XOUT_H = 0x3B
SAMPLE_HZ = 100
GYRO_FULL_SCALE_DPS = 1000
GYRO_COUNTS_PER_DPS = 32.8  # FS_SEL=2
GYRO_CLIP_DPS = 32767 / GYRO_COUNTS_PER_DPS


class ICM20600:
    def __init__(self, bus, address):
        self.bus, self.address = bus, address
        ident = bus.read_byte_data(address, WHO_AM_I)
        if ident != 0x11:
            raise OSError(f"ICM-20600 ID = 0x{ident:02X}, expected 0x11")
        self._write(PWR_MGMT_1, 0x80)  # device reset
        time.sleep(0.1)
        self._write(PWR_MGMT_1, 0x01)  # wake, auto-select clock
        self._write(PWR_MGMT_2, 0x00)  # all axes enabled
        self._write(CONFIG, 0x03)      # gyro low-pass filter, 1 kHz internal rate
        self._write(SMPLRT_DIV, 1000 // SAMPLE_HZ - 1)
        self._write(GYRO_CONFIG, 0x10)  # FS_SEL=2, ±1000 degrees/s
        self._write(ACCEL_CONFIG, 0x00)  # ±2 g
        self._write(ACCEL_CONFIG2, 0x03)  # accelerometer low-pass filter
        time.sleep(0.05)

    def _write(self, register, value):
        self.bus.write_byte_data(self.address, register, value)

    def read(self):
        data = self.bus.read_i2c_block_data(self.address, ACCEL_XOUT_H, 14)
        if len(data) != 14:
            raise OSError(f"Short ICM-20600 sample: {len(data)} bytes")
        ax, ay, az, _, gx, gy, gz = struct.unpack(">7h", bytes(data))
        return tuple(v / 16384.0 for v in (ax, ay, az)), tuple(v / GYRO_COUNTS_PER_DPS for v in (gx, gy, gz))
