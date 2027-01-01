# Sensor drivers and acquisition

The only code that talks to the chips over I2C (needs `smbus2`).

| File | Public names | Job |
|---|---|---|
| `icm20948.py` | `IMU`, `mag_to_body` | ICM-20948 + AK09916 driver. `IMU(bus, address).read()` → `(accel g, gyro °/s, mag µT or None)`, all in the board (accel/gyro) axes. Opening it **resets the chip**. |
| `icm20600.py` | `ICM20600` | Burst reads acceleration in g and angular velocity in °/s on an open bus. Opening resets the chip. |
| `sensor_pcb.py` | `SensorPCB` | Routes both PCB sensors through one switch channel and returns acceleration, angular velocity, field, IMU read time and MMC conversion midpoint. |
| `mmc5983.py` | `MMC`, `counts`, `field_ut` | MMC5983MA driver. `read()` → `(field µT in chip axes, monotonic time)`, from one SET/RESET pair, which removes the chip's own drift. |

- **Used by:** `earth_cancel.py` only. No other package imports this one.
- **Settings:** `I2C_*`, `MMC_I2C_ADDRESS`, `MMC_BANDWIDTH_HZ` in `config.py`.
- **Tests:** `tests/test_imu.py`, `tests/test_sensor_pcb.py`, and `tests/test_server.py`.
- **Watch out:** the axis map in `mag_to_body` is `(x, -y, -z)`, from the datasheet. Don't change it to the MPU-9250's `(y, x, -z)`.

## PCB timing

The shared acquisition loop in `earth_cancel.py` calls `SensorPCB.read()` directly and passes
the reading to GlobalCoordinateFieldEstimator and any completed sample to GlobalCoordinatePositionEstimator. The route lock covers channel selection and both sensor reads. The MMC runs
first. Its timestamp is the midpoint of the software-observed SET and RESET
conversion completions. The IMU timestamp is taken after its register read.
The field estimator uses the latest stored IMU pose at or before the
magnetic timestamp. If no such pose is available, the loop continues reading
the IMU and magnetometer and skips that magnetic reading.

The PCB raw-read target is 100 Hz. The field path emits one output per three
magnetic readings, about 33 Hz at the target rate. Bus and conversion time
can reduce the achieved rate. Fast turns can magnify errors from both the
SET/RESET conversion window and the discrete pose lookup.

## Legacy timing and reconnects

The ICM-20948 path timestamps after the register reads and uses a configured
magnetic age for the integrated AK09916. It emits a field output every five
fresh magnetic readings.

In either mode, the shared loop retries `OSError` after `I2C_RETRY_DELAY_S`
(0.5 seconds) and notifies GlobalCoordinateFieldEstimator after reopening. See
[architecture](architecture.md#threads-locks-and-failure-handling) for retained state.
