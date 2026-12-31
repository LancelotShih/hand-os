"""Acquire a single ICM-20600/MMC5983MA PCB behind the bench I²C switches."""

from contextlib import contextmanager
import errno
import threading
import time

from magtrack_src.hardware.icm20600 import ICM20600, SAMPLE_HZ
from magtrack_src.hardware.mmc5983 import MMC

PCB_CHANNELS = {0x71: 0, 0x73: 1}
_ROUTE_LOCK = threading.Lock()
_ADDRESS_NACK = {errno.ENXIO, errno.EREMOTEIO}


class SensorPCB:
    def __init__(self, bus, address, *, switch, channel, mmc_address):
        from smbus2 import SMBus

        self.bus = SMBus(bus)
        self.switch, self.channel = switch, channel
        self._next_read = 0.0
        try:
            with self._route():
                self.imu = ICM20600(self.bus, address)
                self.mmc = MMC(bus, mmc_address, bus_handle=self.bus)
        except BaseException:
            self.bus.close()
            raise

    def _disable_other_switch(self, switch):
        try:
            self.bus.write_byte(switch, 0)
        except OSError as write_error:
            if write_error.errno not in _ADDRESS_NACK:
                raise
            # A NACK during a write can also come from a switch that is
            # present. Check its address before treating it as unplugged.
            try:
                self.bus.read_byte(switch)
            except OSError as read_error:
                if read_error.errno in _ADDRESS_NACK:
                    return
                raise
            raise OSError(write_error.errno, f"Could not disable I²C switch 0x{switch:02x}") from write_error

    @contextmanager
    def _route(self):
        with _ROUTE_LOCK:
            for switch in PCB_CHANNELS:
                if switch != self.switch:
                    self._disable_other_switch(switch)
            try:
                self.bus.write_byte(self.switch, 1 << self.channel)
                yield
            finally:
                self.bus.write_byte(self.switch, 0)

    def read(self):
        delay = self._next_read - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        with self._route():
            self._next_read = time.monotonic() + 1 / SAMPLE_HZ
            field, measured_at = self.mmc.read()
            accel, gyro = self.imu.read()
            imu_at = time.monotonic()
        return accel, gyro, field, imu_at, measured_at

    def close(self):
        self.bus.close()
